"""ai-observability RCA agent (Story 2).

Public surface:
    rca.callbacks.airflow_on_failure_callback  — gắn vào DAG default_args
    rca.worker.main                             — long-running consumer
    rca.validation.main                         — CLI để eval accuracy

Internals (không gọi trực tiếp từ Airflow):
    rca.agent, rca.tools, rca.llm_client, rca.queue, rca.storage
"""

__version__ = "0.2.0"
