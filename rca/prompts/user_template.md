# Failed Airflow task

**RCA ID**: {rca_id}
**Cluster**: {cluster} ({env})
**Occurred at**: {occurred_at} (UTC)

## Airflow context
- DAG: `{dag_id}`
- Task: `{task_id}`
- Run: `{run_id}`
- Try number: {try_number}
- Map index: {map_index}
- Operator: `{operator}`
- Host: `{hostname}`
- Airflow log URL: {log_url}

## Exception
- Class: `{exception_class}`
- Message: {exception_message}

### Traceback
```
{exception_traceback}
```

## Recent task log lines (last {log_lines_count} lines pre-fetched from Elasticsearch)
```
{recent_log_lines}
```

## Your task
Apply the RCA methodology from your system instructions. Use tools to gather evidence as needed,
then produce the final RCAReport.
