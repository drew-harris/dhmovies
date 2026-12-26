"""Choose CI suites for the checked-out tree. Only a full PR run can save work."""
import json
import os
import subprocess

PR_SUITES = ["packages", "playback"]
FULL = [*PR_SUITES, "release"]


def github(path):
    return json.loads(subprocess.check_output(["gh", "api", path], timeout=15))


def verified_run(repo, head, tree):
    # A PR run's head_sha is the branch tip, not the merge tree it tested.
    # Look up the final gate on that exact attempt, never a PR-supplied artifact.
    runs = github(f"repos/{repo}/actions/workflows/ci.yml/runs"
                  f"?event=pull_request&head_sha={head}&status=success&per_page=5")
    for run in runs["workflow_runs"]:
        if (run["event"] != "pull_request" or run["conclusion"] != "success"
                or run["head_sha"] != head or (run["head_repository"] or {}).get("full_name") != repo):
            continue
        jobs = github(f"repos/{repo}/actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs")
        for job in jobs["jobs"]:
            if (job["name"] == "test" and job["conclusion"] == "success"
                    and any(step["name"] == f"Verified tree {tree}" and step["conclusion"] == "success"
                            for step in job["steps"])):
                return run["id"]
    return None


def suites(event, tree, parents, base, repo):
    if event == "pull_request":
        # README.md and skills are Linux test fixtures. Diff errors run both PR suites.
        if base and subprocess.run([
            "git", "diff", "--quiet", "--no-renames", "--ignore-submodules=none", base, "HEAD", "--", ".",
            ":(exclude,glob)docs/*.md", ":(exclude)PLAN.md", ":(exclude)AGENTS.md",
        ]).returncode == 0:
            return []
        return PR_SUITES
    if event != "push":
        raise ValueError(f"Unexpected CI event: {event}")
    if len(parents) == 2:
        try:
            run = verified_run(repo, parents[1], tree)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
            print("::warning::Unable to verify PR checks. Running all suites.")
        else:
            if run:
                print(f"Reusing PR run {run} for tree {tree}. Building and testing the release.")
                return ["release"]
    return FULL


if __name__ == "__main__":
    tree, *parents = subprocess.check_output(
        ["git", "show", "-s", "--format=%T %P", "HEAD"], text=True).split()
    selected = suites(os.environ["GITHUB_EVENT_NAME"], tree, parents,
                      os.getenv("BASE"), os.environ["GITHUB_REPOSITORY"])
    print("Selected suites:", selected)
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        print(f"tree={tree}", file=out)
        print(f"suites={json.dumps(selected)}", file=out)
