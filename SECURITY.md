# Security Policy

## Supported Versions

Security fixes are maintained on the `main` branch for the current `1.0.x` release line.

| Version | Supported |
| ------- | --------- |
| 1.0.x   | Yes       |

## Reporting a Vulnerability

Please **do not** disclose suspected security vulnerabilities in public GitHub issues, pull requests, or discussions.

Report vulnerabilities privately via GitHub Security Advisories for this repository, or contact the maintainer privately using the contact details listed on [jasonpauledwards.com](https://jasonpauledwards.com/).

Include as much context as possible:
- Affected component or endpoint
- Impact and preconditions (for example, local loopback vs. network exposure)
- Minimal reproduction steps or proof of concept

You can expect an acknowledgement within 72 hours and coordinated remediation before any public disclosure.

## Implemented Security Controls

### Authentication & Origin Protection
- **API Key Guard**: When `ATLAS_API_KEY` is configured, all `/api/*` endpoints (except `/api/health`) require a matching `x-api-key` header verified via `secrets.compare_digest`. WebSocket clients at `/ws` authenticate via the first WebSocket frame within a 5-second timeout rather than URL query parameters.
- **Fail-Closed Production Mode**: Setting `ATLAS_ENV=production` (the default in `compose.yaml`) requires a non-empty `ATLAS_API_KEY` at startup. Known placeholder keys (such as `replace-me-with-a-long-random-secret`) are rejected in all environments.
- **Loopback Guard in Development**: When `ATLAS_API_KEY` is unset in non-production environments, API and WebSocket access is restricted to direct loopback connections (`127.0.0.1` / `::1`) without proxy forwarding headers (`X-Forwarded-For`, `X-Real-IP`, `Forwarded`, `Via`) and without cross-site `Sec-Fetch-Site` or cross-origin `Origin` headers.
- **Cross-Site WebSocket Hijacking Prevention**: `/ws` checks the `Origin` header against the request `Host` header before accepting upgrades and bounds concurrent connections and frame sizes.

### Input, Database, and Export Hardening
- **Static Parameterized SQL**: All SQL statements are static string literals with bound parameters (`?`) and escaped `LIKE` wildcards.
- **Strict Field Validation**: Collection names, field allowlists, data types, string lengths, enum values, `YYYY-MM-DD` due dates, positive integer foreign keys, and hex color codes (`#rgb` / `#rrggbb`) are validated server-side before database writes.
- **XSS-Safe Frontend Rendering**: The UI constructs DOM nodes directly (`document.createElement` / `Text` nodes) without `innerHTML` or inline `onclick` handlers, paired with a `Content-Security-Policy` (`script-src 'self'`).
- **CSV Formula Sanitization**: `/api/meta/export?format=csv` prefixes string cells starting with `=`, `+`, `-`, `@`, `\t`, or `\r` (including after leading spaces) with a single quote (`'`) to prevent spreadsheet formula execution.

### Abuse Prevention & Runtime Hardening
- **Security Headers**: Responses include `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy`, `Content-Security-Policy`, and `Cache-Control: no-store` on `/api/*`.
- **Request Limits & Rate Limiting**: Write payloads are bounded to `1 MiB` (`413 Payload Too Large`), and per-IP sliding-window rate limiting (`ATLAS_RATE_LIMIT_PER_MIN`, default `120`/min) and auth-failure throttling (`20`/min) mitigate brute-force and DoS traffic.
- **Sanitized Error Handling**: Unexpected server exceptions are logged server-side and return a generic `500 Internal server error` payload without stack traces or internal file paths.
- **Container Hardening**: `Dockerfile` runs as non-root user `atlas` with a built-in `HEALTHCHECK`, and `compose.yaml` enforces `read_only: true`, `no-new-privileges:true`, `cap_drop: [ALL]`, bounded memory/PIDs, and a `127.0.0.1` loopback port binding.

## Operational Scope & Best Practices

- **Single-Operator Guard**: `ATLAS_API_KEY` provides single-operator shared-secret protection, not multi-user authentication or RBAC.
- **Static Assets**: `/` and `/static/*` remain accessible without `x-api-key` so browsers can load the connection prompt; do not store secrets inside static files.
- **Network Exposure**: Never expose the application directly to untrusted networks over plain HTTP. Use an SSH tunnel or a TLS-terminating reverse proxy with strong access controls.
- **Secret Storage**: Browser sessions store the entered API key in `sessionStorage` for the active tab only.
