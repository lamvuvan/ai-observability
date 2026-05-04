"""Test fixtures và env stubs.

Set env vars trước khi `rca.config` được import — pydantic-settings sẽ đọc trong constructor.
"""

import os
import sys

# Stub các secret bắt buộc để Settings() không crash trong CI/dev không có .env
os.environ.setdefault("OPENAI_API_KEY", "sk-test-stub")
os.environ.setdefault("ES_PASSWORD", "test-pass")
os.environ.setdefault("RCA_REDIS_URL", "redis://localhost:6379/15")  # DB 15 ít va chạm

# Alerter env stubs
os.environ.setdefault("ALERTER_WEBHOOK_TOKEN", "test-token")
os.environ.setdefault("ALERTER_SLACK_WEBHOOK_URL", "https://hooks.slack.test/T0/B0/X")
os.environ.setdefault("ALERTER_JIRA_BASE_URL", "https://atlassian.test")
os.environ.setdefault("ALERTER_JIRA_EMAIL", "bot@kiotviet.com")
os.environ.setdefault("ALERTER_JIRA_API_TOKEN", "jira-test-token")

# Đảm bảo tests/fixtures/ resolvable từ CWD
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
