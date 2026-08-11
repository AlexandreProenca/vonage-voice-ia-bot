# Security Policy

## Supported Versions

We provide security updates for the latest version on the `main` branch.

| Version | Supported          |
| ------- | ------------------ |
| main    | :white_check_mark: |

---

## Reporting a Vulnerability

If you discover a potential security vulnerability in **Vonage Voice Bot**, please **do not** open a public issue.

Instead, please report security concerns privately to the project maintainers:

- **Private Disclosure**: Submit a report via GitHub Security Advisories or contact the repository owner directly.
- **Details to include**:
  - Description of the vulnerability and potential risk.
  - Step-by-step instructions or Proof of Concept (PoC) to reproduce.
  - Affected components or environment variables.

We will acknowledge receipt of your vulnerability report within 48 hours and work on a resolution promptly.

---

## Security Best Practices for Operators

When deploying **Vonage Voice Bot** in production:

1. **Protect Secrets**: Never check `.env`, `VONAGE_PRIVATE_KEY` (`*.key`, `*.pem`), `OPENAI_API_KEY`, or `DASHBOARD_TOKEN` into version control.
2. **WebSocket Authorization**: Always set `VONAGE_WS_AUTH_TOKEN` in production to prevent unauthorized calls from connecting to `/voice`.
3. **Dashboard Protection**: Always set a strong `DASHBOARD_TOKEN` to secure monitoring endpoints and live runtime configuration.
4. **HTTPS / TLS**: Host the bot behind a reverse proxy (e.g., Traefik, Nginx) that enforces HTTPS for webhooks and WSS for WebSocket connections.
