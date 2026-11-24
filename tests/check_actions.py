import urllib.request
import json

url = "https://api.github.com/repos/chldnrwo/YoutubeSummary/actions/runs?per_page=3"
req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
try:
    with urllib.request.urlopen(req) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        for r in data.get("workflow_runs", []):
            commit_id = r.get("head_commit", {}).get("id", "")[:7]
            msg = r.get("head_commit", {}).get("message", "").splitlines()[0]
            print(f"Workflow: {r.get('name')}, Status: {r.get('status')}, Conclusion: {r.get('conclusion')}, Commit: {commit_id} ({msg})")
except Exception as e:
    print(f"Error checking actions: {e}")
