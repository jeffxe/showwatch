# Responsible Use & Terms of Service Policy

ShowWatch is designed as an accessible, local-first personal booking assistant for individual cinema goers in Coimbatore. It is built strictly for personal convenience and adheres to responsible automation standards.

## Principles & Boundaries

1. **Personal Single-User Operation**: ShowWatch is strictly for booking personal movie tickets for individual use or family members. It contains no multi-account, bulk ticket acquisition, or commercial syndication features.
2. **Strict Resale & Scalping Prohibition**: This software must **never** be used for scalping, ticket resale, or commercial arbitrage.
3. **Respect for Platform Resources**:
   - Polling intervals are strictly enforced with a mandatory minimum of 60 seconds (with randomized jitter).
   - Single browser instance only; no concurrency or parallel scraping engines.
   - Exponential backoff is automatically triggered on rate limits (HTTP 429/403) and halts entirely after repeated blocks.
4. **No Evasion or Spoofing**:
   - ShowWatch does not use proxies, VPN rotators, browser fingerprint spoofers, or stealth cloaking plugins.
   - CAPTCHAs, bot detections, and Cloudflare challenges are never automated or bypassed; ShowWatch pauses and defers directly to the user.
5. **Human Control Over Financial Transactions**:
   - ShowWatch never collects, stores, or inputs sensitive payment credentials (CVVs, PINs, OTPs).
   - Payment execution is strictly guarded by an explicit kill switch and one-click maximum guard.
   - Financial approval remains exclusively inside the user's authenticated banking or UPI application.

Use this software responsibly and in accordance with BookMyShow's Terms of Service and applicable laws.

> **Disclaimer**: Automated access to third-party websites may conflict with the platform's Terms of Service. ShowWatch is provided as a local-first personal convenience tool; use is strictly at the user's own risk.
