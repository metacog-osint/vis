"""When the last build deployed the site: reads one run's jobs JSON (GitHub's actions/runs/{id}/jobs) on stdin and
prints the completed_at of the build job's deploy step if that step succeeded, else nothing.

build.yml's gate job runs this over the newest completed runs, so a run whose deploy succeeded counts even when a
later step (the private archive step) turned the job red. The fallback cron is then skipped as usual, and a red
archive step does not cause a second full build.

"Commit history/" also runs after the deploy and is not read here: that step never fails the job (after three
failed pushes it warns and ends), so its outcome says nothing. A run whose history push failed still counts as a
deploy, and the next build logs those changes from the last state on main."""
from __future__ import annotations

import json
import sys

JOB = "build"
STEP = "Deploy site/ to Cloudflare Pages"


def deployed_at(doc: dict) -> str | None:
    for job in doc.get("jobs") or []:
        if job.get("name") != JOB:
            continue
        for step in job.get("steps") or []:
            if step.get("name") == STEP and step.get("conclusion") == "success" and step.get("completed_at"):
                return step["completed_at"]
    return None


def main() -> int:
    try:
        doc = json.load(sys.stdin)
    except ValueError:
        return 0
    got = deployed_at(doc if isinstance(doc, dict) else {})
    if got:
        print(got)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
