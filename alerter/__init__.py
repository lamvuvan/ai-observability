"""ai-observability alerter (Story 3).

2 inbound paths gộp về 1 routing engine:
  1. Redis stream `rca:results`  ← RCA worker (Story 2 reactive alert)
  2. HTTP POST /webhook/proactive ← Kibana alerting rules (proactive alert)

1 outbound logic:
  - Severity routing (CRITICAL/HIGH → Jira + Slack; MEDIUM → Slack; LOW → silent audit)
  - Dedup theo cooldown (Redis SET NX TTL)
  - Audit mọi alert vào ES data stream `alerts-*`
  - State open/close trong ES index `alerts-state` để comment tiếp ticket cũ
"""

__version__ = "0.3.0"
