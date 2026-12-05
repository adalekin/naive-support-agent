# naive-support-agent

A Telegram assistant for support staff. A staff member forwards a client's message or describes a case. The assistant checks the organization's data, code and interface, then says what happened, whose error it is, what to tell the client and who does what next. It only reads and advises. It changes no data, refunds nothing, files no tasks and never writes to clients. When it can't find the answer, it calls a responsible person and hands over what it has already checked.

In groups, mention the configured bot username (`TELEGRAM_BOT_USERNAME`) to start or continue a case. Mentioning a person or replying in a case without tagging the bot does not trigger a response. An authorized escalation responder can still take over a case by replying without tagging the bot. In private chats, no mention is needed.

Nothing about the organization or its product is in this repository. Each installation brings its own instructions, sources, chats and identity provider.

## What an installation needs

- A Telegram bot. In BotFather, set the bot up in this order:
  1. `/setprivacy` → Disable. Without it the bot never sees a mention of itself in a group.
  2. Add the bot to the organization's internal groups. Use only groups of staff, never a chat that has clients in it.
  3. `/setjoingroups` → Disable. Nobody can add the bot anywhere else after that. If it is added to an unlisted group anyway, it leaves right away.
- An OpenID Connect provider with the device authorization grant (RFC 8628) and `offline_access` on for the assistant's client. The client needs two roles: one that gives access to the assistant and one for the responsible people it calls. A staff member writes to the bot, signs in at the provider with the code the bot sends, and their Telegram account gets bound to their account. On every request the assistant asks the provider whether the account is still enabled and still holds the role. Disabling the account or taking the role away ends access on the next message.
- Sources. Two kinds are supported: MCP servers (a database, logs, an error tracker, a task tracker, a browser) and a git repository of the code. Every source is read-only, and the assistant calls only the tools the installation lists. Give each source access that can't write anyway. An MCP server is reached in one of three ways: `stdio` starts it inside the assistant's container, so it has to be in the image; `http` (streamable HTTP) and `sse` reach a server over the network, with `token_env` naming the variable that holds its bearer token if it asks for one. A server that isn't in the image can run as another container of the assistant's pod (`extraContainers` in the chart), reached at `localhost`.
- A test account of the product, optional. It must have no money and no saved way to pay. The browser source is started signed in to it, and the assistant walks the client's path there.
- PostgreSQL for the assistant's own data: bindings, cases, the journal.
- Either an Anthropic API key or an Anthropic Google Cloud workspace with Google Application Default Credentials (ADC).

## Instructions

The installation mounts a directory:

```
instructions/
  10-cases.md     how to investigate, where the data is, known failures
  20-rules.md     who may do what, compensation rules
  30-tone.md      language and tone of the answers
  sources.toml    the sources and the fields with personal data
```

All `*.md` files are joined in name order and open the system prompt. `dev/instructions/` has an example, including the format of `sources.toml`. The assistant reads the directory at start, so restart it after changing the instructions. It won't start without them.

## Personal data

Emails and phone numbers are swapped for labels in every text before it reaches the model. Names and payment data are swapped too when they sit in the fields `sources.toml` lists. People see the real values in the bot's answers under a spoiler, which opens on a tap. Pictures and videos of clients are sent under a spoiler as well. Two gaps remain. Names written inside a client's own text, and the client's files, go to the model as they are. And a field is known by its name, so a query that renames a personal column or joins it into another one returns its values unmasked: the instructions of an installation whose sources take SQL should tell the model to select those columns under their own names.

In the assistant's database, the conversation of a case, its labels and the messages waiting to be handled are encrypted with `ENCRYPTION_KEY`, as are the staff's tokens. A case nobody worked on for `CASE_RETENTION_DAYS` is deleted with all of that. The journal keeps who asked about which client and when. A scheduled check counts as work, so a case that waits for a fix stays. Changing the key makes the stored cases and bindings unreadable.

## Settings

All settings come from the environment. Required settings have no default. The optional reply reader below is disabled unless explicitly configured.

| Variable | |
|---|---|
| `TELEGRAM_BOT_TOKEN` | secret |
| `TELEGRAM_BOT_USERNAME` | without the `@` |
| `TELEGRAM_EGRESS` | `direct` or `proxy` |
| `TELEGRAM_PROXY_URL` | with `proxy`; secret, may carry a password |
| `TELEGRAM_GROUPS` | numbers of the internal groups, comma separated; empty means private chats only |
| `LOCALE` | `ru` or `en`: the assistant's own messages (answers follow the instructions) |
| `OIDC_ISSUER`, `OIDC_CLIENT_ID` | |
| `OIDC_CLIENT_SECRET` | secret |
| `OIDC_ROLES_CLAIM` | dotted path to the roles in an access token, e.g. `resource_access.support-assistant.roles` |
| `ROLE_SUPPORT`, `ROLE_OWNER`, `ROLE_ESCALATION` | the role that gives access; the role of responsible people, who get the summary and the notices about new bindings; the role of the people the questions are escalated to |
| `ROLE_ANALYTICS`, `ANALYTICS_ROLES_CLAIM` | the role of people who may ask for aggregate figures (totals, breakdowns), and where the provider lists it; it may be a role of another application, e.g. `resource_access.admin-panel.roles` |
| `MODEL_PROVIDER` | required: `anthropic` or `anthropic_google_cloud`; no automatic switching |
| `ANTHROPIC_API_KEY` | secret; required only for `anthropic` |
| `ANTHROPIC_GOOGLE_CLOUD_PROJECT`, `ANTHROPIC_GOOGLE_CLOUD_WORKSPACE_ID` | required for `anthropic_google_cloud` |
| `GOOGLE_APPLICATION_CREDENTIALS` | path to an ADC JSON file for Google Cloud; mount it read-only |
| `MODEL_EGRESS` | `direct` or `proxy`; Google Cloud requires `direct` and no `MODEL_PROXY_URL` |
| `MODEL_PROXY_URL` | with `proxy`; secret, may carry a password |
| `MODEL`, `MODEL_EFFORT` | e.g. `claude-opus-5-5`, `high` |
| `CASE_TOKEN_BUDGET` | tokens one request about a case may spend |
| `INSTRUCTIONS_DIR` | the instructions directory |
| `ENCRYPTION_KEY` | secret: a Fernet key that encrypts the staff's offline tokens and the data of cases |
| `CASE_RETENTION_DAYS` | after how many days without a turn a case is deleted |
| `FOLLOWUP_INTERVAL_MINUTES` | how often cases waiting for a fix are checked again |
| `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD` | `DB_PASSWORD` is secret |

The variables named in `sources.toml` (`env`, `token_env`) are passed to their source and to nothing else.

### Optional old-reply reader

In a Telegram basic group, Bot API can omit the original message of an old reply. Bot and user accounts also have different message IDs. An installation can enable a private reader sidecar to recover that original for an authorized staff request. Existing complete Bot API originals take precedence. Ordinary group messages are still ignored and never archived.

The acknowledgment carries a random, persisted `ctx_…` turn marker. The worker starts the context lookup and investigation only after successful delivery is recorded in the turn. Delivery failure, or an uncertain outcome after 60 seconds, closes the turn with an explicit error without reading the original. A worker retry or restart never resends a marked acknowledgment. In the fixed group, the reader searches only messages by the configured bot, matches that exact marker, then follows the actual reply chain: bot acknowledgment → authorized staff trigger → direct original. It never maps IDs by text or time. Missing, ambiguous, forwarded or cross-chat chains are unavailable, not guessed. A genuinely non-reply staff message needs no original. Existing requests without a marker cannot be recovered this way.

Before enabling, obtain explicit consent for a Telegram user session. **The session grants access to the account, not just this group.** Only the reader code restricts it to one group. Provision a fresh, separately authorized session outside the application. Never copy a session already in use on another host: Telegram can invalidate a duplicated authorization key. Login and session provisioning are not part of the bot or Helm chart.

1. Build the sidecar: `docker build --target reply-reader -t reply-reader:VERSION -f server/docker/Dockerfile server`. The default bot image does not contain Telethon.
2. Give only the sidecar `REPLY_READER_API_ID`, `REPLY_READER_API_HASH`, `REPLY_READER_SESSION` (Telethon StringSession). Keep them out of the bot container and `sources.toml`.
3. Set fixed `REPLY_READER_CHAT_ID`, numeric `REPLY_READER_BOT_ID` and `REPLY_READER_BOT_USERNAME` (without `@`). The user account must already belong to the group. The username is resolved to verify the numeric bot identity. This setup targets basic groups; a session without the peer's access hash cannot resolve an uncached private supergroup.
4. Set required `REPLY_READER_EGRESS=direct` or `proxy` explicitly for the sidecar. In proxy mode, supply `REPLY_READER_PROXY_URL` through a sidecar-only Secret reference: `socks5://[user:password@]host:port`. Percent-encode credentials in the URL; the reader decodes them and resolves destinations through the proxy. The optional reader extra includes `python-socks[asyncio]`. Direct mode rejects a nonempty proxy URL; proxy mode requires a valid SOCKS5 URL. There is no direct fallback. The bot's own Telegram egress settings do not configure the separate reader.
5. Give both containers the same random transport token, at least 32 characters: sidecar `REPLY_READER_TOKEN`, bot `TELEGRAM_REPLY_READER_TOKEN`. In the bot set `TELEGRAM_REPLY_READER_URL=http://127.0.0.1:8099/mcp` and `TELEGRAM_REPLY_READER_CHAT_ID` to the same fixed group, already listed in `TELEGRAM_GROUPS`. All three bot settings are required together. The endpoint binds only to loopback and requires the bearer token.
6. Adapt `deploy/helm/reply-reader.example.yaml` as an installation-only overlay. Fill the empty IDs and bot username, replace the image tag, and provision its two referenced Secrets separately. Append the reader to the existing `extraContainers` list: Helm replaces lists rather than appending them. The chart exposes only the transport token to the bot. Do not commit credentials or installation IDs.

The private tool is not exposed to the model. The worker invokes it only after staff authorization. Lookup is bounded to 3 searches of at most 3 bot results and 30 seconds including media download. Search indexing may lag; an unavailable original is explicitly reported to the model. Only the direct original is read, with at most one file of 20 MiB; unsupported files and albums are explicit incomplete context. Media processing has a separate 120-second bound. No nearby messages or album siblings are substituted. Text uses the existing personal-data masking; files have the same privacy limits as normal attachments. Context lives only in the encrypted case conversation and is deleted with that case. No separate history archive or message-content log is created.

## Running locally

```bash
docker compose up -d
```

This starts PostgreSQL and a Keycloak with the realm `support`. The realm has a client `support-assistant` with the device grant and three users: `anna` (support), `oleg` (support, owner, escalation) and `eve` (no role). Each password is the same as the user name.

```bash
cd server
uv sync
uv run pytest
# Include the optional reader and its local MCP/MTProto-fake tests:
uv run --extra reply-reader pytest
```

The tests use the `assistant_test` database of that PostgreSQL and fake every outside service. No test reaches Telegram, the provider or the model. To run the assistant itself with a bot of your own, put its settings in the environment and run `uv run alembic upgrade head`, then `uv run python cmd/bot/main.py`. Telegram hands a bot's updates to one reader only, so don't run it locally while the same bot runs elsewhere.

## Deploying

The Helm chart is in `deploy/helm/naive-support-agent`, and `ci/example-values.yaml` there is a complete example. A tag `vX.Y.Z` publishes the images `ghcr.io/adalekin/naive-support-agent:X.Y.Z` and `ghcr.io/adalekin/naive-support-agent:reply-reader-X.Y.Z`, and the chart to `oci://ghcr.io/adalekin/charts`. The chart runs one pod (a second reader of the bot's updates would conflict) and a migrations Job; the assistant waits for the schema before it reads anything.

## License

MIT
