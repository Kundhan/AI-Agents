# Runbook: demo-job

Batch job on Cloud Run jobs, every half hour. Owner: data-team.

## Failed executions or task attempts

Read the failed attempt's logs. Attempts that stall until `task_timeout` usually mean a slow
input: raise the timeout or split the work. Retries can hide failing attempts, so a run that
"succeeded" after retries still needs a look.

## Zero-record runs

The run succeeded but processed nothing (`demo_job_zero_record_runs`). Check the run's summary
line (`records_processed`) and the input source it reads; downstream reports will be empty.
