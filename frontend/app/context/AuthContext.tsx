"use client";

/**
 * AuthContext — v2 auth wiring (NUM-461)
 *
 * - Access token lives in React state only (never localStorage / sessionStorage).
 * - Refresh token stored in localStorage under "cc_refresh_token".
 * - On mount: silent refresh if a refresh token exists (survives hard reload).
 * - On every API call: auto-retry once on 401 after refreshing the access token.
 * - Workspace state derived from /auth/v2/me after each token issuance.
 */

import {
  createContext,
  useContext,
  useState,
  useEffect,
  useCallback,
  useRef,
  ReactNode,
} from "react";
import { useRouter } from "next/navigation";

import { intercept402 } from "@/app/lib/api";
import { BillingBlock, syncBillingFromBlock } from "@/app/lib/billing";
import { capture, identifyRep, resetIdentity, setConsent } from "@/app/lib/posthog";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

export interface WorkspaceInfo {
  id: string;
  name: string;
  role: string;
}

export interface AuthUser {
  user_id: string;
  name: string;
  email: string;
  /** Persisted locale preference (NUM-756). Null when never set; client falls back to NEXT_LOCALE cookie. */
  locale?: string | null;
  workspace_id: string;
  role: string;
  session_id: string;
  workspaces: WorkspaceInfo[];
  consentAttested?: boolean;
  consentRequiredCopyVersion?: string;
  /**
   * Which product this workspace runs (NUM-1100). "meeting" accounts land in
   * the dedicated (meet) shell — meeting-assistant chrome, no sales nav, no
   * paywall. Defaults to "sales" when the backend omits it.
   */
  productMode?: "sales" | "meeting";
  /**
   * NUM-1520: mirror of the backend SALES_SURFACE_ENABLED kill switch. When
   * false the legacy sales routers are unmounted (every /calls, /dashboard, …
   * API call 404s), so routing must keep the session in the (meet) shell no
   * matter what productMode says. Undefined (older backend) preserves the
   * pre-kill-switch productMode-only behavior.
   */
  salesSurfaceEnabled?: boolean;
  /**
   * NUM-1739: the workspace's Paddle billing posture, resolved server-side
   * by the SAME check the hard gate uses. Inlined on /auth/v2/me so the
   * shell can decide whether to paint the checkout gate on first paint,
   * with no flash of product surface the backend would then 402.
   * Undefined on an older backend, which the shell reads as "no gate".
   */
  billing?: BillingBlock;
}

/**
 * NUM-1166: the post-auth landing route for a user. Meeting-mode accounts go
 * to the (meet) shell; sales managers/owners to the dashboard; sales reps to
 * their calls. Every entry point that adopts a session (password login, Google
 * callback, invite accept, activation) must route through this so meeting-mode
 * users never land in the sales app.
 * NUM-1520: with the sales surface killed (salesSurfaceEnabled === false)
 * every account lands in /meetings — the sales routes have no backing API.
 */
export function homePathForUser(user: {
  productMode?: string | null;
  role?: string | null;
  salesSurfaceEnabled?: boolean;
}): string {
  if (user.productMode === "meeting") return "/meetings";
  if (user.salesSurfaceEnabled === false) return "/meetings";
  return user.role === "manager" || user.role === "owner"
    ? "/dashboard"
    : "/calls";
}

/**
 * What password login resolved to, so the login page can decide what to do
 * next (NUM-1349). `unverified` means the session is valid and stored but the
 * email is not confirmed — login() deliberately skips its internal redirect so
 * the caller can hold the user on the verification-resend nudge, and hands back
 * `homePath` (where the user *would* have gone) to power a non-blocking
 * "continue anyway" affordance. `onboarding` users were already routed to the
 * wizard, so there is nothing left for the caller to do.
 */
export type LoginOutcome =
  | { status: "authenticated" }
  | { status: "unverified"; homePath: string }
  | { status: "onboarding" };

interface AuthContextValue {
  currentUser: AuthUser | null;
  isManager: boolean;
  /** True when the active workspace runs the meeting-assistant product (NUM-1100). */
  isMeetingMode: boolean;
  accessToken: string | null;
  /** @deprecated Use accessToken. Kept for backward compat during v1→v2 migration. */
  token: string | null;
  login: (email: string, password: string) => Promise<LoginOutcome>;
  logout: () => Promise<void>;
  switchWorkspace: (workspaceId: string) => Promise<void>;
  /** Authenticated fetch — auto-refreshes token on 401 once before giving up. */
  authFetch: (input: RequestInfo, init?: RequestInit) => Promise<Response>;
  /** True while the initial silent-refresh is in flight (prevents redirect flicker). */
  initializing: boolean;
  /**
   * Adopt a token pair minted by another flow (onboarding wizard, invite accept,
   * OAuth callback) and load the user profile so route guards in (app)/layout
   * see a populated currentUser before navigating.
   */
  bootstrapSession: (
    accessToken: string,
    refreshToken: string,
  ) => Promise<AuthUser>;
  /**
   * Re-load `/auth/v2/me` against the current access token and replace
   * `currentUser`. Used after the AttestationModal POSTs consent so the
   * layout gate auto-hides without a full reload (NUM-779).
   */
  refetchMe: () => Promise<void>;
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

const REFRESH_KEY = "cc_refresh_token";

/**
 * NUM-1490: why the last session ended WITHOUT the user asking (silent-refresh
 * failure = expiry / token_version bump; account_deactivated 403s). The
 * desktop shell reads this key when its /login gate swaps in the native
 * sign-in screen, so the user sees "you were signed out" instead of a bare
 * sign-in form. Cleared on every voluntary path (login, logout, session
 * adoption) so no stale message survives a normal sign-in cycle.
 */
const SESSION_ENDED_KEY = "cc_session_ended";
const API = process.env.NEXT_PUBLIC_API_URL ?? "";

async function apiCall(
  path: string,
  opts: RequestInit,
  accessToken?: string | null,
): Promise<Response> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(opts.headers as Record<string, string>),
  };
  if (accessToken) {
    headers["Authorization"] = `Bearer ${accessToken}`;
  }
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 15_000);
  try {
    return await fetch(`${API}${path}`, {
      ...opts,
      headers,
      signal: controller.signal,
    });
  } finally {
    clearTimeout(timeout);
  }
}

// ---------------------------------------------------------------------------
// Context
// ---------------------------------------------------------------------------

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const router = useRouter();
  const [accessToken, setAccessToken] = useState<string | null>(null);
  const [currentUser, setCurrentUser] = useState<AuthUser | null>(null);
  const [initializing, setInitializing] = useState(true);

  // NUM-693: keep PostHog identity in sync with the in-context user so
  // every client event lands on the right distinct_id and workspace
  // group. resetIdentity on logout prevents the next login from
  // inheriting the prior distinct_id.
  // NUM-604: gate capturing on workspace.consent_attested and fire
  // app_session_started once per authenticated session.
  const sessionStartedRef = useRef(false);
  useEffect(() => {
    if (!currentUser) {
      sessionStartedRef.current = false;
      return;
    }
    setConsent(Boolean(currentUser.consentAttested));
    identifyRep(currentUser.user_id, currentUser.workspace_id, {
      role: currentUser.role,
    });
    if (!sessionStartedRef.current) {
      capture("app_session_started", { role: currentUser.role });
      sessionStartedRef.current = true;
    }
  }, [currentUser]);

  // NUM-1739: keep the billing gate store in lockstep with the `billing`
  // block /auth/v2/me inlines. Doing it here rather than in each layout
  // means login, silent refresh, workspace switch and refetchMe all feed
  // the gate through one path, so a workspace switch into an unsubscribed
  // workspace raises the gate immediately instead of waiting for the
  // first 402. Clearing on logout stops the gate persisting across users.
  useEffect(() => {
    syncBillingFromBlock(currentUser?.billing);
  }, [currentUser?.billing]);

  // Ref so callbacks always close over the current token without stale closure.
  const tokenRef = useRef<string | null>(null);
  tokenRef.current = accessToken;

  // ------------------------------------------------------------------
  // fetchMe — load user + workspace data from /auth/v2/me
  // ------------------------------------------------------------------
  const fetchMe = useCallback(async (token: string): Promise<AuthUser | null> => {
    const res = await apiCall("/auth/v2/me", { method: "GET" }, token);
    if (!res.ok) return null;
    return res.json() as Promise<AuthUser>;
  }, []);

  // ------------------------------------------------------------------
  // performRefresh — exchange refresh token for new token pair
  // ------------------------------------------------------------------
  const performRefresh = useCallback(async (): Promise<string | null> => {
    const stored = localStorage.getItem(REFRESH_KEY);
    if (!stored) return null;
    const res = await apiCall("/auth/v2/refresh", {
      method: "POST",
      body: JSON.stringify({ refresh_token: stored }),
    });
    if (!res.ok) {
      // NUM-1490: record WHY before dropping the token — the desktop shell
      // surfaces the reason on its sign-in screen. "account_deactivated" is
      // the machine-readable 403 detail from /auth/v2/refresh; everything
      // else (expiry, rotation race, token_version bump) reads as "expired".
      let reason = "expired";
      try {
        const body = await res.clone().json();
        if ((body as { detail?: string }).detail === "account_deactivated") {
          reason = "deactivated";
        }
      } catch {
        // No parseable body — keep the generic reason.
      }
      localStorage.setItem(SESSION_ENDED_KEY, reason);
      localStorage.removeItem(REFRESH_KEY);
      return null;
    }
    const data = await res.json();
    const newAccess: string = data.access_token;
    const newRefresh: string = data.refresh_token;
    localStorage.removeItem(SESSION_ENDED_KEY);
    localStorage.setItem(REFRESH_KEY, newRefresh);
    setAccessToken(newAccess);
    tokenRef.current = newAccess;
    return newAccess;
  }, []);

  // ------------------------------------------------------------------
  // Silent refresh on mount (survives hard reload)
  // ------------------------------------------------------------------
  useEffect(() => {
    let cancelled = false;
    (async () => {
      const stored = localStorage.getItem(REFRESH_KEY);
      if (stored) {
        const newToken = await performRefresh();
        if (newToken && !cancelled) {
          const user = await fetchMe(newToken);
          if (!cancelled && user) setCurrentUser(user);
        }
      }
      if (!cancelled) setInitializing(false);
    })();
    return () => {
      cancelled = true;
    };
  }, [performRefresh, fetchMe]);

  // ------------------------------------------------------------------
  // login
  // ------------------------------------------------------------------
  const login = useCallback(
    async (email: string, password: string) => {
      const res = await apiCall("/auth/v2/login", {
        method: "POST",
        body: JSON.stringify({ email, password }),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error((data as { detail?: string }).detail ?? "Invalid credentials");
      }
      const data = await res.json();

      // NUM-783 test affordance: ONBOARDING_FORCE_EMAILS users come back from
      // /auth/v2/login with an onboarding token instead of a workspace
      // session, so we route them through the wizard like a fresh signup.
      // Wipe any prior refresh token so the next silent-refresh doesn't
      // hop them straight back into /dashboard.
      const ot: string | undefined = data.onboarding_token;
      if (ot) {
        localStorage.removeItem(REFRESH_KEY);
        setAccessToken(null);
        tokenRef.current = null;
        setCurrentUser(null);
        sessionStorage.setItem("onboarding_token", ot);
        router.push("/onboarding");
        return { status: "onboarding" } as const;
      }

      const at: string = data.access_token;
      const rt: string = data.refresh_token;

      localStorage.removeItem(SESSION_ENDED_KEY);
      localStorage.setItem(REFRESH_KEY, rt);
      setAccessToken(at);
      tokenRef.current = at;

      const user = await fetchMe(at);
      if (!user) throw new Error("Failed to load user profile");
      setCurrentUser(user);

      // NUM-1100: meeting-assistant accounts land in the (meet) shell, never
      // the sales dashboard/calls surfaces.
      const homePath = homePathForUser(user);

      // NUM-1349: allow-in-with-nudge. The session is valid and adopted, but
      // if the email is still unverified we skip the redirect and let the
      // caller hold the user on the resend nudge. `email_verified` is only
      // false on this password path (null on refresh/onboarding responses),
      // so an explicit `=== false` avoids nudging those flows.
      if (data.email_verified === false) {
        return { status: "unverified", homePath } as const;
      }

      router.push(homePath);
      return { status: "authenticated" } as const;
    },
    [router, fetchMe],
  );

  // ------------------------------------------------------------------
  // bootstrapSession — adopt a token pair minted elsewhere
  // ------------------------------------------------------------------
  const bootstrapSession = useCallback(
    async (newAccess: string, newRefresh: string) => {
      localStorage.removeItem(SESSION_ENDED_KEY);
      localStorage.setItem(REFRESH_KEY, newRefresh);
      setAccessToken(newAccess);
      tokenRef.current = newAccess;
      const user = await fetchMe(newAccess);
      if (!user) throw new Error("Failed to load user profile");
      setCurrentUser(user);
      // NUM-1166: return the profile so session-adopting callers (Google
      // callback, invite accept, activation) can route by productMode instead
      // of hardcoding /dashboard.
      return user;
    },
    [fetchMe],
  );

  // ------------------------------------------------------------------
  // refetchMe — reload /auth/v2/me against the current token (NUM-779)
  // ------------------------------------------------------------------
  const refetchMe = useCallback(async () => {
    const token = tokenRef.current;
    if (!token) return;
    const user = await fetchMe(token);
    if (user) setCurrentUser(user);
  }, [fetchMe]);

  // ------------------------------------------------------------------
  // logout
  // ------------------------------------------------------------------
  const logout = useCallback(async () => {
    const token = tokenRef.current;
    if (token) {
      // Best-effort — fire and forget
      apiCall("/auth/v2/logout", { method: "POST" }, token).catch(() => {});
    }
    // Voluntary sign-out: clear any stale "you were signed out" reason so the
    // desktop shell doesn't show it after a logout the user chose (NUM-1490).
    localStorage.removeItem(SESSION_ENDED_KEY);
    localStorage.removeItem(REFRESH_KEY);
    setAccessToken(null);
    setCurrentUser(null);
    tokenRef.current = null;
    resetIdentity();
    router.push("/login");
  }, [router]);

  // ------------------------------------------------------------------
  // switchWorkspace
  // ------------------------------------------------------------------
  const switchWorkspace = useCallback(
    async (workspaceId: string) => {
      const token = tokenRef.current;
      if (!token) return;
      const res = await apiCall(
        "/auth/v2/switch-workspace",
        {
          method: "POST",
          body: JSON.stringify({ workspace_id: workspaceId }),
        },
        token,
      );
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(
          (data as { detail?: string }).detail ?? "Failed to switch workspace",
        );
      }
      const data = await res.json();
      const newAccess: string = data.access_token;
      setAccessToken(newAccess);
      tokenRef.current = newAccess;

      // Reload user with new workspace context
      const user = await fetchMe(newAccess);
      if (user) setCurrentUser(user);
    },
    [fetchMe],
  );

  // ------------------------------------------------------------------
  // authFetch — wraps fetch with Bearer header + single 401 retry
  // ------------------------------------------------------------------
  const authFetch = useCallback(
    async (input: RequestInfo, init?: RequestInit): Promise<Response> => {
      const makeReq = (token: string | null) => {
        const headers: Record<string, string> = {
          ...(init?.headers as Record<string, string>),
        };
        if (token) headers["Authorization"] = `Bearer ${token}`;
        return fetch(input, { ...init, headers });
      };

      let res = await makeReq(tokenRef.current);
      if (res.status === 401) {
        const newToken = await performRefresh();
        if (newToken) {
          res = await makeReq(newToken);
        } else {
          // Refresh also failed — force logout
          localStorage.removeItem(REFRESH_KEY);
          setAccessToken(null);
          setCurrentUser(null);
          router.push("/login");
        }
      }
      // NUM-1490: a deactivated account 403s on every call while its access
      // token stays valid — without this, the app sits half-broken (erroring
      // requests, no sign-out) until the token expires. The detail string is
      // minted by deps.current_principal and asserted in the backend tests.
      if (res.status === 403) {
        try {
          const body = await res.clone().json();
          if (
            (body as { detail?: string }).detail === "User account is not active"
          ) {
            localStorage.setItem(SESSION_ENDED_KEY, "deactivated");
            localStorage.removeItem(REFRESH_KEY);
            setAccessToken(null);
            setCurrentUser(null);
            tokenRef.current = null;
            router.push("/login");
            return res;
          }
        } catch {
          // 403 without a parseable body — fall through.
        }
      }
      // NUM-779: 403 `consent_required` means the active workspace is
      // un-attested. Flip currentUser.consentAttested locally so the
      // layout gate renders the AttestationModal instead of letting the
      // 403 surface to feature code as a generic error. The response is
      // still returned untouched so callers can short-circuit.
      if (res.status === 403 && currentUser?.consentAttested) {
        try {
          const body = await res.clone().json();
          if (body && (body as { detail?: string }).detail === "consent_required") {
            setCurrentUser((u) => (u ? { ...u, consentAttested: false } : u));
          }
        } catch {
          // 403 without a parseable body — leave the gate alone.
        }
      }
      // NUM-672: surface 402 quota-gate responses to the paywall store
      // before handing the response back to the caller.
      return intercept402(res);
    },
    [performRefresh, router, currentUser?.consentAttested],
  );

  return (
    <AuthContext.Provider
      value={{
        currentUser,
        isManager:
          currentUser?.role === "manager" || currentUser?.role === "owner",
        isMeetingMode: currentUser?.productMode === "meeting",
        accessToken,
        token: accessToken, // backward-compat alias
        login,
        logout,
        switchWorkspace,
        authFetch,
        initializing,
        bootstrapSession,
        refetchMe,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used within AuthProvider");
  return ctx;
}
