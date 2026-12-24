"""Замер API квартала 5479 внутри действующего backend Linux."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import time
from urllib.request import Request, urlopen
from uuid import uuid4


def call(path, body=None, content="application/json"):
    request = Request("http://127.0.0.1:8000/api/" + path, body, {"Content-Type": content})
    with urlopen(request, timeout=3600) as response:
        return json.load(response)


def main():
    source = Path(sys.argv[1])
    task = call("scenario-assignments", json.dumps(dict(baseline_id="city", block_ids=["block:5479"],
                generation=True, management_version="project-3")).encode())
    token = uuid4().hex
    fields = dict(assignment_id=task["id"], assignment_version=task["version"], name="5479 " + token)
    header = f'--{token}\r\nContent-Disposition: form-data; name="'
    data = "".join(f'{header}{k}"\r\n\r\n{v}\r\n' for k, v in fields.items())
    data += f'{header}buildings"; filename="{source.name}"\r\nContent-Type: application/geo+json\r\n\r\n'
    args = ("scenarios?progress_id=" + token, data.encode() + source.read_bytes() + f"\r\n--{token}--\r\n".encode(),
            "multipart/form-data; boundary=" + token)
    stages = []
    peak = 0
    start = time.monotonic()
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(call, *args)
        while not future.done():
            value = call("scenario-progress/" + token)
            rss = Path("/proc/1/status").read_text().split("VmRSS:")[1].split()[0]
            peak = max(peak, int(rss))
            if value:
                row = [value[k] for k in ("percent", "stage", "criterion")]
                assert not stages or stages[-1][1] <= row[0]
                if not stages or stages[-1][1:] != row:
                    stages.append([round(time.monotonic() - start, 3), *row])
                    print(*stages[-1], flush=True)
            time.sleep(.2)
        result = future.result()
    duration = time.monotonic() - start
    assert any(step[1] > 10 for step in stages), "Получен готовый результат"
    start = time.monotonic()
    reopened = call(*args)
    assert reopened["id"] == result["id"]
    stats = dict(file=source.name, inputs=result["input_hashes"], baseline=task["baseline_version"],
                 assignment=task["id"], run=result["id"], seconds=duration, peak_kib=peak,
                 reopen=time.monotonic() - start, stages=stages)
    target = Path("/app/artifacts/benchmarks")
    target.mkdir(exist_ok=True)
    (target / (result["id"] + ".json")).write_text(json.dumps(stats, ensure_ascii=False))
    print({k: v for k, v in stats.items() if k != "stages"}, flush=True)


if __name__ == "__main__":
    main()
