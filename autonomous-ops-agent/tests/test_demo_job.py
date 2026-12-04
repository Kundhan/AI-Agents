import job as demo_job


def run(env, chance=0.99):
    slept = []
    summary = demo_job.main(env=env, sleep=slept.append, chance=lambda: chance)
    return summary, slept


def test_normal_run_processes_every_record():
    summary, slept = run({"RECORDS": "100"})
    assert summary["records_processed"] == 100
    assert summary["event"] == "job_summary"
    assert slept == []


def test_zero_records_fault_still_reports_success():
    summary, _ = run({"RECORDS": "100", "FAULT_ZERO_RECORDS": "1"})
    assert summary["records_processed"] == 0
    assert summary["checksum"] == 0


def test_slow_fault_stalls_when_the_dice_say_so():
    _, slept = run({"FAULT_SLOW_RATE": "0.5", "FAULT_SLOW_SECONDS": "90"}, chance=0.1)
    assert slept == [90.0]


def test_slow_fault_skips_the_stall_otherwise():
    _, slept = run({"FAULT_SLOW_RATE": "0.5"}, chance=0.9)
    assert slept == []


def test_task_position_comes_from_cloud_run():
    summary, _ = run({"CLOUD_RUN_TASK_INDEX": "2", "CLOUD_RUN_TASK_ATTEMPT": "1"})
    assert (summary["task_index"], summary["attempt"]) == (2, 1)
