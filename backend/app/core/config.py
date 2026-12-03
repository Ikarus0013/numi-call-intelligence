import os

from dotenv import load_dotenv

load_dotenv()


class Settings:
    database_url: str = os.getenv("DATABASE_URL", "")
    minio_endpoint: str = os.getenv("MINIO_ENDPOINT", "localhost:9000")
    minio_access_key: str = os.getenv("MINIO_ACCESS_KEY", "minioadmin")
    minio_secret_key: str = os.getenv("MINIO_SECRET_KEY", "minioadmin")
    claude_api_key: str = os.getenv("CLAUDE_API_KEY", "")
    # NUM-1046: central LLM client wrapper (app/core/llm_client.py). Every
    # coaching / scoring / live-hint model call routes through the wrapper;
    # the model ids + endpoint come from here, never hardcoded at a call site.
    # This is the prerequisite for the NUM-1045 self-host migration — swapping
    # Anthropic 1P for a self-hosted vLLM OpenAI-compatible endpoint becomes a
    # config + wrapper change, not a sweep across 10 files. Empty LLM_BASE_URL
    # uses the Anthropic SDK default; LLM_API_KEY defaults to CLAUDE_API_KEY so
    # today's Anthropic path is byte-for-byte unchanged.
    llm_base_url: str = os.getenv("LLM_BASE_URL", "")
    llm_api_key: str = os.getenv("LLM_API_KEY", "") or os.getenv("CLAUDE_API_KEY", "")
    # NUM-1047: transport style for the wrapper. "anthropic" (default) keeps the
    # production path byte-for-byte unchanged on the Anthropic Messages API.
    # "openai" routes chat() through the OpenAI /v1/chat/completions transport
    # (vLLM self-host per NUM-1045, or the Option-C EU-managed fallback), with
    # guided/structured decoding forced on the forced-tool paths and the response
    # normalized back to the Anthropic .content / tool_use block contract every
    # call site already reads. Flip only once a candidate endpoint exists.
    llm_api_style: str = os.getenv("LLM_API_STYLE", "anthropic")
    # Scoring/analysis tier (replaces the hardcoded claude-sonnet-4-6 across the
    # V1 + V3 coaching, practice, insights, crm-delta and email call sites).
    llm_model_scoring: str = os.getenv("LLM_MODEL_SCORING", "claude-sonnet-4-6")
    # Live-hints tier (latency-critical, replaces claude-haiku-4-5-20251001).
    llm_model_live_hints: str = os.getenv(
        "LLM_MODEL_LIVE_HINTS", "claude-haiku-4-5-20251001"
    )
    hubspot_webhook_secret: str = os.getenv("HUBSPOT_WEBHOOK_SECRET", "")
    jwt_secret: str = os.getenv("JWT_SECRET", "")
    # Previous signing secret kept valid for verification during rotation.
    # Sign always uses JWT_SECRET; verify accepts JWT_SECRET then JWT_SECRET_PREVIOUS.
    jwt_secret_previous: str = os.getenv("JWT_SECRET_PREVIOUS", "")
    jwt_algorithm: str = os.getenv("JWT_ALGORITHM", "HS256")
    whisper_device: str = os.getenv("WHISPER_DEVICE", "cpu")
    # NUM-725: env-tunable model size. Default matches the Dockerfile
    # pre-bake (`large-v3`). Setting WHISPER_MODEL_NAME to a smaller model
    # (`medium`, `small`, or distilled variant) trades accuracy for CPU
    # latency on small staging/dev boxes; first run on a non-default value
    # pays an HF download since only large-v3 weights are baked.
    whisper_model_name: str = os.getenv("WHISPER_MODEL_NAME", "large-v3")
    # NUM-725 / NUM-1551: wall-clock budget per transcription. Worker stalls
    # (a hung MinIO read, a native CTranslate2 deadlock, OOM-killed inference)
    # used to leave the call stuck at `transcribing` forever; the timeout
    # fires, the worker is killed + respawned, and the call advances to
    # `error` so the user sees a real outcome. Since NUM-1551 the budget is
    # duration-scaled (see `transcription._timeout_for_duration`): a flat
    # value killed Ron's 46-min meeting twice at ~60% transcribed. These two
    # knobs are only the FLOOR (short/unknown files) and the CEILING (hard cap
    # so a genuinely hung worker cannot burn the box for a day).
    transcription_timeout_seconds: int = int(
        os.getenv("TRANSCRIPTION_TIMEOUT_SECONDS", "900")
    )
    # Ceiling default sized for prod (2-core, large-v3-turbo int8, ~0.54x
    # realtime => wall clock ~1.85x audio duration): 14400 s covers a 90-min
    # recording (~10000 s measured) with headroom. NUM-1393 (box resize)
    # roughly halves the required ceiling per core doubling.
    transcription_timeout_ceiling_seconds: int = int(
        os.getenv("TRANSCRIPTION_TIMEOUT_CEILING_SECONDS", "14400")
    )
    # NUM-1535: upload admission control on the shared single-worker Whisper
    # pool (meetings AND sales-calls funnel through it). A synchronized burst
    # otherwise serializes behind one worker while every upload still 202s with
    # zero backpressure and the FE spins forever. These three knobs are a
    # behavioural guard, revertible by env (two-way door):
    #  * hard_cap — backlog depth (jobs pending/transcribing) at/above which a
    #    HUMAN upload is refused with 429 + Retry-After. Bounds the unbounded
    #    202s and protects the box; bot-capture forwards are exempt (already-
    #    recorded audio must not be dropped). 24 leaves generous headroom over
    #    the pilot's ~10-tester burst while still capping a pathological pile-up.
    #  * queue_threshold — backlog above which we frame the accepted upload as
    #    honestly "queued" (queue_position + estimated_wait_s) instead of a bare
    #    "transcribing", so the UI can say "3rd in line, ~N min" rather than an
    #    indefinite spinner. Below it, a shallow 1-2 deep queue reads as normal.
    #  * seconds_per_job — rough per-transcription cost used only for the
    #    estimated-wait / Retry-After math. Tune after the sustained 7/hr run.
    meeting_whisper_backlog_hard_cap: int = int(
        os.getenv("MEETING_WHISPER_BACKLOG_HARD_CAP", "24")
    )
    meeting_whisper_queue_threshold: int = int(
        os.getenv("MEETING_WHISPER_QUEUE_THRESHOLD", "2")
    )
    meeting_whisper_seconds_per_job: int = int(
        os.getenv("MEETING_WHISPER_SECONDS_PER_JOB", "150")
    )
    frontend_url: str = os.getenv("FRONTEND_URL", "http://localhost:3000")
    openai_api_key: str = os.getenv("OPENAI_API_KEY", "")
    # NUM-1049: self-hosted multilingual embeddings for the insights manager-RAG
    # path (app/services/embeddings.py). Replaces OpenAI text-embedding-3-small
    # (US, 1536-dim) with an in-EU OpenAI-compatible embeddings server (HF Text
    # Embeddings Inference or vLLM) serving bge-m3 (1024-dim, strong on German).
    # No OpenAI SDK on this path — we POST /v1/embeddings over httpx so audio,
    # storage, transcription AND RAG search all stay in-EU (sovereignty close-out
    # for insights.py). EMBEDDINGS_BASE_URL is the server origin including the
    # /v1 suffix, e.g. "http://embeddings:8080/v1"; empty raises a clear config
    # error rather than silently reaching a US endpoint. EMBEDDINGS_DIM must match
    # the transcripts.embedding pgvector column dimension (migration 0041).
    embeddings_base_url: str = os.getenv("EMBEDDINGS_BASE_URL", "")
    embeddings_api_key: str = os.getenv("EMBEDDINGS_API_KEY", "")
    embeddings_model: str = os.getenv("EMBEDDINGS_MODEL", "BAAI/bge-m3")
    embeddings_dim: int = int(os.getenv("EMBEDDINGS_DIM", "1024"))
    embeddings_timeout_seconds: float = float(
        os.getenv("EMBEDDINGS_TIMEOUT_SECONDS", "30")
    )
    # NUM-1708: hard length cap applied in embeddings.embed_texts BEFORE the
    # POST. bge-m3 only survives whole transcripts because TEI runs with
    # --auto-truncate, a vendor flag we do not want to depend on, so the cap
    # lives in our client to keep it portable across any OpenAI-compatible
    # endpoint. 15,000 chars is ~6,000 tokens at a pessimistic 2.5 chars/token
    # and ~4,400 at German's real ~3.4, both well under the 8,192-token input
    # limit. Note this is *tighter* than what TEI applies today (see the honest
    # caveat on embeddings._truncate): raise it toward ~16,000 to recover tail
    # if a reindex shows the truncation count costing recall, lower it if a
    # vendor tightens its limit, 0 disables the cap entirely (not recommended
    # — it re-opens the over-length 400 on endpoints without auto-truncate).
    embeddings_max_input_chars: int = int(
        os.getenv("EMBEDDINGS_MAX_INPUT_CHARS", "15000")
    )
    # NUM-1703: client-side batch cap for POST /v1/embeddings. Servers enforce a
    # per-request input limit and reject anything over it — TEI answers
    # `422 {"message":"batch size N > maximum allowed batch size 32", ...}`
    # (measured, not assumed: proof run 41920698161). Its
    # `max_client_batch_size` is the default 32 on model-box, and
    # Mistral's La Plateforme has its own cap for the NUM-1699 cutover. A long
    # meeting chunks into far more than 32 passages, so `embed_texts` splits the
    # input into batches of this size and concatenates in input order. Env knob
    # rather than a literal so ops can lower it (CPU box memory headroom, see
    # NUM-1393) or raise it for a higher-limit provider without a rebuild.
    # Orthogonal to the cap above: that bounds each input's LENGTH, this bounds
    # how many inputs ride in one request.
    embeddings_max_batch_size: int = max(
        1, int(os.getenv("EMBEDDINGS_MAX_BATCH_SIZE", "32"))
    )
    fathom_api_key: str = os.getenv("FATHOM_API_KEY", "")
    fathom_webhook_secret: str = os.getenv("FATHOM_WEBHOOK_SECRET", "")
    hubspot_private_app_token: str = os.getenv("HUBSPOT_PRIVATE_APP_TOKEN", "")
    redis_url: str = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    deepgram_api_key: str = os.getenv("DEEPGRAM_API_KEY", "")
    # NUM-336: coaching pipeline routing. "v1" = archived prod pipeline,
    # "v2" = new architecture (Phase 0+). Shadow mode runs both in parallel
    # for safe rollout; the v1 path remains user-visible.
    coaching_pipeline_version: str = os.getenv("COACHING_PIPELINE_VERSION", "v1")
    coaching_shadow_mode: bool = os.getenv("COACHING_SHADOW_MODE", "false").lower() in ("1", "true", "yes")
    # NUM-337: pyannote.audio speaker diarization requires a HF token to
    # download speaker-diarization-3.1 weights. Empty disables diarization.
    huggingface_token: str = os.getenv("HUGGINGFACE_TOKEN", "")
    # NUM-419: Loops transactional email. Empty LOOPS_API_KEY puts the sender
    # in no-op mode (logs the intended send, returns False) so dev and tests
    # never make outbound HTTP. Template IDs are created in the Loops UI.
    loops_api_key: str = os.getenv("LOOPS_API_KEY", "")
    loops_tx_verify_email_id: str = os.getenv("LOOPS_TX_VERIFY_EMAIL_ID", "")
    loops_tx_password_reset_id: str = os.getenv("LOOPS_TX_PASSWORD_RESET_ID", "")
    # NUM-611: onboarding-wizard invite email template (sent from
    # /onboarding/invites). Empty falls back to no-op + log line.
    loops_tx_invite_id: str = os.getenv("LOOPS_TX_INVITE_ID", "")
    # NUM-572: data-export + account-deletion transactional templates.
    loops_tx_export_ready_id: str = os.getenv("LOOPS_TX_EXPORT_READY_ID", "")
    loops_tx_deletion_scheduled_id: str = os.getenv("LOOPS_TX_DELETION_SCHEDULED_ID", "")
    loops_tx_deletion_executed_id: str = os.getenv("LOOPS_TX_DELETION_EXECUTED_ID", "")
    # NUM-412: signed AVV PDF download notification. Empty falls back to no-op
    # + log line (dev/test). Template variables: signer_name, workspace_name,
    # avv_version, pdf_url.
    loops_tx_avv_signed_id: str = os.getenv("LOOPS_TX_AVV_SIGNED_ID", "")
    # NUM-1740: PLG lifecycle sequences. All sends go through ONE generic
    # plain-text transactional template (data variables: subject, body);
    # the four sequences, their timing and exit conditions live in
    # app/services/lifecycle_emails.py. Flag default OFF; the engine also
    # no-ops when the template id is missing, so a half-configured box can
    # never send.
    lifecycle_emails_enabled: bool = os.getenv(
        "LIFECYCLE_EMAILS_ENABLED", "false"
    ).lower() in ("1", "true", "yes")
    loops_tx_lifecycle_generic_id: str = os.getenv(
        "LOOPS_TX_LIFECYCLE_GENERIC_ID", ""
    )
    # Ron's cal.com/Calendly link for the 'book 15 min' CTA. Sequences that
    # need it are skipped while it is empty.
    lifecycle_booking_url: str = os.getenv("LIFECYCLE_BOOKING_URL", "")
    # NUM-533: PostHog Cloud EU product analytics. Empty POSTHOG_API_KEY puts
    # the client in no-op mode (capture() returns silently) so dev and tests
    # never emit outbound events. EU host fixed to avoid region drift.
    posthog_api_key: str = os.getenv("POSTHOG_API_KEY", "")
    posthog_host: str = os.getenv("POSTHOG_HOST", "https://eu.i.posthog.com")
    # NUM-563: HMAC-SHA256 secret for the rep-invite token suffix. The full
    # token is `base64url(token_bytes(32)).{hmac8}` where hmac8 is a short
    # HMAC suffix used as a cheap pre-DB signature check. Empty in tests/dev
    # is allowed; production must set this to a 32-byte random value.
    invite_secret: str = os.getenv("INVITE_SECRET", "")
    # NUM-563: public URL prefix for the activation link sent to invitees.
    # Combined with the raw token: f"{invite_activation_base_url}?token=<raw>".
    invite_activation_base_url: str = os.getenv(
        "INVITE_ACTIVATION_BASE_URL", "http://localhost:3000/activate"
    )
    # NUM-600: app version injected at build time for analytics common props.
    app_version: str = os.getenv("APP_VERSION", "dev")
    # NUM-1164: which product surface a NEW workspace lands in. 'meeting' makes
    # the AI meeting assistant the default signup destination; 'sales' reverts
    # to the sales-coaching app. Applied at workspace creation (auth_v2 +
    # onboarding) and as the /me fallback. Reversible via env alone — no
    # migration, and existing workspaces are never touched. Any unrecognised
    # value falls back to 'meeting' so a typo can't strand signups in a bad
    # shell.
    default_product_mode: str = (
        os.getenv("DEFAULT_PRODUCT_MODE", "meeting").strip().lower()
        if os.getenv("DEFAULT_PRODUCT_MODE", "meeting").strip().lower()
        in ("sales", "meeting")
        else "meeting"
    )
    # NUM-1520: kill switch for the legacy sales-coaching surface. Default
    # OFF: the 12 legacy sales routers (/calls, /dashboard, /deals,
    # /performance, /insights, /triage, /practice, /training, /coaching,
    # /anchor-labeler, /webhooks/hubspot, /ws/live) are not mounted and 404.
    # Shared routers (auth, settings, quota, consent, meetings, /mcp/v1)
    # stay mounted regardless. Set SALES_SURFACE_ENABLED=true to bring the
    # full sales product back — nothing is deleted, this is a two-way door.
    sales_surface_enabled: bool = os.getenv("SALES_SURFACE_ENABLED", "false").lower() in ("1", "true", "yes")
    # NUM-610: Google OAuth. Disabled by default; set GOOGLE_OAUTH_ENABLED=true
    # + GOOGLE_CLIENT_ID + GOOGLE_CLIENT_SECRET in production to enable.
    # APP_BASE_URL is the backend API origin used as the OAuth redirect URI.
    google_oauth_enabled: bool = os.getenv("GOOGLE_OAUTH_ENABLED", "false").lower() in ("1", "true", "yes")
    google_client_id: str = os.getenv("GOOGLE_CLIENT_ID", "")
    google_client_secret: str = os.getenv("GOOGLE_CLIENT_SECRET", "")
    app_base_url: str = os.getenv("APP_BASE_URL", "http://localhost:8000")
    # NUM-1466: desktop (Electron) Google OAuth via the system browser + a
    # numi:// deep-link back (RFC 8252, Authorization Code + PKCE for native
    # apps). Gated separately from the web flow so it can be dark-launched.
    # DESKTOP_REDIRECT_URI is the ONLY custom-scheme URI the callback is
    # allowed to 302 to — the server-side redirect allowlist for the desktop
    # return leg (the deep-link is untrusted input, so it is a fixed constant,
    # never client-supplied). No session token is ever placed on this URL.
    desktop_oauth_enabled: bool = os.getenv("DESKTOP_OAUTH_ENABLED", "false").lower() in ("1", "true", "yes")
    desktop_redirect_uri: str = os.getenv("DESKTOP_REDIRECT_URI", "numi://auth/callback")
    # NUM-1248: Google Calendar auto-join connect flow (NUM-1245). A SEPARATE
    # opt-in surface from login OAuth — it requests the sensitive
    # `calendar.events.readonly` scope offline (refresh token) to know *when* to
    # join. Disabled by default; enabling needs the shared GOOGLE_CLIENT_ID/
    # SECRET plus CALENDAR_TOKEN_ENC_KEY below. The Google project stays in
    # Testing mode (≤100 whitelisted users, sensitive scope, zero verification
    # wait) for the Zaandata pilot; verification runs in parallel for GA.
    google_calendar_connect_enabled: bool = os.getenv(
        "GOOGLE_CALENDAR_CONNECT_ENABLED", "false"
    ).lower() in ("1", "true", "yes")
    # NUM-1248: reversible-encryption key for stored Google Calendar refresh
    # tokens (app/core/crypto.py). A Fernet key = urlsafe-base64 32 bytes;
    # generate with `python -c "from cryptography.fernet import Fernet;
    # print(Fernet.generate_key().decode())"`. Empty makes the connect surface
    # refuse to store a token it cannot protect (503) rather than persisting a
    # plaintext secret. _PREVIOUS keeps an old key valid for decryption during
    # rotation (mirrors JWT_SECRET / JWT_SECRET_PREVIOUS).
    calendar_token_enc_key: str = os.getenv("CALENDAR_TOKEN_ENC_KEY", "")
    calendar_token_enc_key_previous: str = os.getenv(
        "CALENDAR_TOKEN_ENC_KEY_PREVIOUS", ""
    )
    # NUM-1248: comma-separated app-level allowlist of emails permitted to
    # connect Google Calendar during the whitelisted pilot. Belt-and-braces on
    # top of Google's own Testing-mode test-user list. Empty = no app-level
    # restriction (the GOOGLE_CALENDAR_CONNECT_ENABLED flag + Google's test-user
    # list remain the gate); set to the pilot emails to hard-restrict in-app.
    calendar_connect_allowlist: str = os.getenv("CALENDAR_CONNECT_ALLOWLIST", "")
    # NUM-658: comma-separated list of origins allowed to call the API from a
    # browser. Staging sets this to "https://app.numigtm.com".
    cors_allow_origins: str = os.getenv("CORS_ALLOW_ORIGINS", "http://localhost:3000")
    # NUM-670: free-tier ceiling per workspace (NUM-405 §2). Workspaces on
    # plan='free' with no paywall_unlocked_at are gated once
    # calls_processed >= this limit OR 7 days have passed since first_call_at.
    # Env-overridable for cohort tuning without redeploy.
    free_tier_call_limit: int = int(os.getenv("FREE_TIER_CALL_LIMIT", "3"))
    # NUM-670: rolling free-tier trial length in days. Clock starts on the
    # first processed call (NUM-405 §2). Env-overridable like the call cap.
    free_tier_trial_days: int = int(os.getenv("FREE_TIER_TRIAL_DAYS", "7"))
    # NUM-670: Cal.com link surfaced on the paywall response so the frontend
    # can embed the booking widget. Plan §3 default; production may override.
    paywall_cal_link: str = os.getenv(
        "PAYWALL_CAL_LINK", "https://cal.com/ronjunior/meet-greet"
    )
    # NUM-671: HMAC-SHA256 shared secret for the Cal.com booking webhook.
    # Empty in dev/test bypasses signature verification (route still parses
    # the body). Production must set this to the value configured in the
    # Cal.com webhook dashboard.
    cal_webhook_secret: str = os.getenv("CAL_WEBHOOK_SECRET", "")
    # NUM-783: comma-separated allowlist of emails that should be re-routed
    # through the onboarding wizard on every login (test affordance for the
    # NUM-781 onboarding-bug loop). Empty = no-op, behaviour unchanged for
    # all users. On staging, set in the app-host docker compose
    # `.env` (api service); never set in production with a real user's email.
    onboarding_force_emails: str = os.getenv("ONBOARDING_FORCE_EMAILS", "")
    # NUM-1064 / NUM-1062: sovereign meeting-summary LLM. Serves Ministral 3
    # 8B Instruct 2512 (Mistral, EU-origin, Apache-2.0) quantized GGUF on the
    # dedicated Hetzner model box via an OpenAI-compatible endpoint
    # (llama.cpp server for CPU-MVP, vLLM for the NUM-1045 GPU scale tier).
    # NUM-1236: the alias predates the weights — the box briefly served
    # Ministral 8B 2410 (Mistral RESEARCH license, non-commercial) under this
    # name; only Apache-2.0 2512 weights may back it (deploy/model-box/).
    # The client is deliberately provider-agnostic — Ministral -> Mistral
    # Small 24B -> internal Qwen fallback is a pure config swap, no code
    # change, per the NUM-1062 "single LLM-client wrapper" mandate. Empty
    # base_url puts summarize_meeting() in unavailable mode (raises a clear
    # error rather than reaching for a US processor) so the sovereign claim
    # can never silently regress.
    meeting_llm_base_url: str = os.getenv("MEETING_LLM_BASE_URL", "")
    meeting_llm_model: str = os.getenv(
        "MEETING_LLM_MODEL", "ministral-3-8b-instruct"
    )
    # llama.cpp / vLLM ignore the key but the OpenAI SDK requires a non-empty
    # string; "sk-local" is the conventional placeholder for a local endpoint.
    meeting_llm_api_key: str = os.getenv("MEETING_LLM_API_KEY", "sk-local")
    # Wall-clock ceiling for one CPU-batch summary. A 45-60 min meeting on the
    # quantized 8B CPU model is minutes, not seconds; batch/post-meeting so
    # latency is irrelevant (plan §4b). Tune via env on the GPU scale tier.
    meeting_llm_timeout_seconds: int = int(
        os.getenv("MEETING_LLM_TIMEOUT_SECONDS", "900")
    )
    # NUM-1102: public origin the read-only MCP/API surface (`/mcp/v1/...`,
    # NUM-1066) is reachable at, used to build the copy-paste curl/MCP example
    # the Integrations panel shows a user after they mint a token. Staging sets
    # this to "https://api.numigtm.com"; defaults to the backend origin so the
    # example is runnable in local/dev too.
    mcp_public_base_url: str = os.getenv("MCP_PUBLIC_BASE_URL", "") or app_base_url

    # NUM-1160: meeting-recording retention policy, surfaced in-product so the
    # "we keep the raw audio so you can re-run analysis" story is defensible to a
    # sovereignty buyer's compliance team (Zaandata) rather than silent hoarding.
    # 0 = retained until the user hard-deletes the meeting (the honest default:
    # there is no auto-purge cron yet, so we do NOT claim a day count we can't
    # enforce). A positive value states a max retention in days once an automated
    # purge job exists. The user-facing delete (DELETE /meetings/{id}) is the
    # always-available escape hatch regardless of this value.
    meeting_retention_days: int = int(os.getenv("MEETING_RETENTION_DAYS", "0"))

    # NUM-1121: base URL of the NUM-1119 bot orchestrator (the control/status
    # plane that spawns/tears down Vexa bots and exposes the honest join-status
    # channel). It runs next to Vexa on the compute box, reachable only over the
    # private network — the browser never talks to it directly; the backend
    # proxies. Empty when unset, and when empty the "invite Numi" surface reports
    # itself honestly unavailable (503) rather than faking a join.
    vexa_orchestrator_base_url: str = os.getenv("VEXA_ORCHESTRATOR_BASE_URL", "")
    # Optional shared secret; sent as X-Numi-Orchestrator-Key when the
    # orchestrator is configured to require it. Empty -> header omitted.
    vexa_orchestrator_key: str = os.getenv("VEXA_ORCHESTRATOR_KEY", "")

    # NUM-1251: shared secret the standalone auto-dispatch poller sends as
    # X-Numi-Service-Key to the internal POST /internal/calendar/auto-dispatch
    # tick endpoint. It is the ONLY credential on that non-interactive path (no
    # human JWT), so when empty the endpoint refuses the whole surface (503)
    # rather than run unauthenticated.
    auto_dispatch_service_key: str = os.getenv("AUTO_DISPATCH_SERVICE_KEY", "")

    # NUM-1400: open-signup guardrail — per-workspace cap on NEW recorded
    # meetings per calendar month (UTC). Enforced at the two entry points that
    # start paid processing: bot dispatch (POST /meetings/invite) and human
    # upload (POST /meetings/upload). Bot-capture forwards are exempt because
    # their dispatch was already gated and refusing an already-recorded capture
    # would only drop audio. 0 disables the cap (pre-launch default; the
    # open-signup flip checklist sets it — runbooks/NUM-1400-signup-guardrails.html).
    meeting_monthly_quota: int = int(os.getenv("MEETING_MONTHLY_QUOTA", "0"))

    # NUM-1369: flagship Chat surface feature flag. Default false: the `/chat`
    # router is only mounted when this is true, so with the flag off every
    # `/chat/*` path 404s (the router simply isn't in the app). Staging flips
    # it on so the FE (NUM-1368) can exercise CRUD + SSE against real endpoints
    # before bge-m3 retrieval (NUM-1326/1366) lands. Until retrieval is wired,
    # the answer path is an honest grounded:false refusal, never a US API call.
    chat_enabled: bool = os.getenv("CHAT_ENABLED", "false").lower() in (
        "1",
        "true",
        "yes",
    )

    # NUM-1443: Doer v1 extraction feature flag. When true, `process_meeting`
    # runs a single structured extraction call after the summary lands and
    # materialises first-class action_item / decision rows. Default FALSE: no
    # meeting is enriched until the labeled-gold eval (58-meeting corpus,
    # action-item P>=0.80/R>=0.70, decision P>=0.75) is green — "no eval, no
    # flag on". Flipping it needs no image rebuild (env + `compose up -d api`).
    # The DB tables and read surfaces ship regardless; only the write step is
    # gated, so with the flag off the objects simply never populate.
    doer_extraction_enabled: bool = os.getenv(
        "DOER_EXTRACTION_ENABLED", "false"
    ).lower() in ("1", "true", "yes")

    # NUM-1341: server-side wall-clock cap on one auto-dispatch tick. The tick
    # fans out serially over every connection (each a Google window read plus up
    # to one orchestrator spawn per due event), so a handful of slow tenants can
    # push a single tick past the poller's HTTP timeout, which then marks the
    # tick failed and backs off — degrading join latency while the backend is in
    # fact still completing full ticks. Capping here stops STARTING new
    # connections once the budget is spent and returns partial results, so the
    # poller's timeout has a bounded worst case to sit above. 0 disables the cap.
    auto_dispatch_max_tick_seconds: float = float(
        os.getenv("AUTO_DISPATCH_MAX_TICK_SECONDS", "90")
    )

    # ---------------------------------------------------------------- NUM-1739
    # Paddle billing (merchant of record — Paddle owns VAT + invoicing).
    #
    # 'sandbox' or 'production'. This selects the API host AND must match the
    # environment the client-side token was minted in; a sandbox token against
    # the production host fails in the browser with an opaque Paddle.js error,
    # so the value is echoed to the frontend via GET /billing/config rather
    # than duplicated in NEXT_PUBLIC_* env.
    paddle_environment: str = (
        os.getenv("PADDLE_ENVIRONMENT", "sandbox").strip().lower()
        if os.getenv("PADDLE_ENVIRONMENT", "sandbox").strip().lower()
        in ("sandbox", "production")
        else "sandbox"
    )
    # Server-side API key (`pdl_sdbx_apikey_...` / `pdl_live_apikey_...`).
    # SECRET. Used for cancel, portal-session mint, and the sandbox
    # trial-activation call. Empty puts the Paddle client in unavailable mode
    # (raises a clear error) instead of issuing unauthenticated calls.
    paddle_api_key: str = os.getenv("PADDLE_API_KEY", "")
    # Client-side token (`test_...` / `live_...`). NOT a secret — Paddle
    # documents these as safe to publish; they only open a checkout.
    paddle_client_token: str = os.getenv("PADDLE_CLIENT_TOKEN", "")
    # Per-endpoint webhook signing secret (`pdl_ntfset_..._...`). Empty makes
    # POST /webhooks/paddle refuse EVERY delivery with 503 rather than trust
    # an unsigned body — an unauthenticated webhook here can grant a stranger
    # free access by faking `subscription.activated`.
    paddle_webhook_secret: str = os.getenv("PADDLE_WEBHOOK_SECRET", "")
    # The Paddle price the trial subscription is created on. The 7-day free
    # trial and "card required" are properties of THIS price in Paddle
    # (trial_period + requires_payment_method), not of our checkout call —
    # see the go-live checklist. Empty means checkout cannot be opened and
    # /billing/config reports itself unconfigured.
    paddle_price_id: str = os.getenv("PADDLE_PRICE_ID", "")
    # Paddle's own signature docs suggest a 5-second tolerance. That is far
    # too tight for a webhook crossing the public internet into a container
    # whose clock drifts a second or two: legitimate deliveries would be
    # rejected, Paddle would retry, and the subscription projection would lag
    # reality. 300s still bounds replay to a 5-minute window while the
    # event_id ledger (uq_paddle_webhook_events_event_id) makes a replay
    # inside that window a no-op anyway.
    paddle_webhook_tolerance_seconds: int = int(
        os.getenv("PADDLE_WEBHOOK_TOLERANCE_SECONDS", "300")
    )
    # DISPLAY price only, surfaced on the checkout gate so the user sees a
    # number before Paddle.js paints. Paddle's price object is authoritative
    # for what is actually charged — these two must be kept in sync by hand,
    # which is why the amount is config and never a literal in the UI.
    # EUR 29/user/month, set by Ron on NUM-1739 (comment 071ba0e2) over the
    # EUR 49 working default the board started from.
    billing_price_cents: int = int(os.getenv("BILLING_PRICE_CENTS", "2900"))
    billing_price_currency: str = os.getenv("BILLING_PRICE_CURRENCY", "EUR")
    # Trial length, for copy + the day-7 countdown. Must match the Paddle
    # price's trial_period; /billing/config exposes it so a mismatch shows up
    # as wrong copy rather than a silently wrong charge date.
    billing_trial_days: int = int(os.getenv("BILLING_TRIAL_DAYS", "7"))
    # Grace window after a subscription first goes past_due. Paddle runs its
    # own dunning retries over several days; cutting a paying customer off on
    # the first failed retry (an expired card, a bank 3DS prompt) costs more
    # in churn than the few days of service costs us. Measured from
    # past_due_since, so retries cannot extend it indefinitely. 0 = cut off
    # immediately on past_due.
    billing_past_due_grace_days: int = int(
        os.getenv("BILLING_PAST_DUE_GRACE_DAYS", "7")
    )
    # ISO-8601 cutover instant. Workspaces created STRICTLY BEFORE this keep
    # access with no Paddle subscription at all. Without it, flipping
    # BILLING_ENFORCED=true would instantly lock out every existing pilot and
    # Ron's own accounts, none of which has ever seen a checkout. Empty = no
    # grandfathering (every workspace needs a subscription).
    billing_grandfather_before: str = os.getenv("BILLING_GRANDFATHER_BEFORE", "")


settings = Settings()


def billing_enforced() -> bool:
    """NUM-1739 ops kill switch: is the hard billing gate active?

    Read from the environment on EVERY call, like :func:`signup_mode` and
    unlike the import-time ``Settings`` fields. That is the whole point of
    the switch: during an incident ops sets ``BILLING_ENFORCED=false`` in
    the deploy ``.env`` and runs ``docker compose up -d api`` to open the
    gate for everyone — no image rebuild, no code change.

    Fails OPEN, the opposite of :func:`signup_mode`. Any value that is not
    an explicit truthy string leaves the gate OFF. The asymmetry is
    deliberate: a typo in ``SIGNUP_MODE`` wrongly closing signup is loud and
    cheap, but a typo here wrongly closing the gate locks every paying
    customer out of the product they just paid for. Unbilled access is
    recoverable; a day of total lockout is not.

    Default is also OFF so merging this work charges nobody and gates
    nobody. Turning it on is a separate, deliberate, reversible act taken
    after the sandbox e2e passes and the live Paddle account exists.
    """
    return os.getenv("BILLING_ENFORCED", "false").strip().lower() in (
        "1",
        "true",
        "yes",
    )


def signup_mode() -> str:
    """NUM-1400 kill switch: 'open' (default) or 'invite_only'.

    Read from the environment on EVERY call, unlike the import-time Settings
    fields: flipping SIGNUP_MODE in the deploy .env + `docker compose up -d
    api` re-locks signup with no image rebuild, and tests can toggle it with
    monkeypatch.setenv. Any value other than 'open' fails CLOSED
    (invite-only): during an abuse incident a typo must still kill signup —
    a wrongly-closed signup page is loud and cheap, a wrongly-open one is a
    cost incident.
    """
    raw = os.getenv("SIGNUP_MODE", "open").strip().lower()
    return "open" if raw in ("", "open") else "invite_only"


def is_force_onboarding_email(email: str | None) -> bool:
    """True when *email* is in the ONBOARDING_FORCE_EMAILS allowlist (NUM-783).

    Case-insensitive, whitespace-trimmed. Empty allowlist is a no-op default
    so this returns False for every email when the env var is unset.
    """
    raw = settings.onboarding_force_emails
    if not raw or not email:
        return False
    allowlist = {e.strip().lower() for e in raw.split(",") if e.strip()}
    return email.strip().lower() in allowlist


def is_calendar_connect_allowed(email: str | None) -> bool:
    """True when *email* may connect Google Calendar (NUM-1248).

    An EMPTY ``CALENDAR_CONNECT_ALLOWLIST`` means no app-level restriction —
    every authenticated user may connect (Google's Testing-mode test-user list
    and the connect feature flag remain the real gate). When the allowlist is
    set, only those emails pass (case-insensitive, whitespace-trimmed), and a
    missing email is rejected.
    """
    raw = settings.calendar_connect_allowlist
    if not raw:
        return True
    if not email:
        return False
    allowlist = {e.strip().lower() for e in raw.split(",") if e.strip()}
    return email.strip().lower() in allowlist
