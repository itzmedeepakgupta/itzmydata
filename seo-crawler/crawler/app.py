"""
Flask front-end for the SEO Crawler.

Run:
    pip install -r requirements.txt
    python app.py
Then open http://localhost:5000
"""

import csv
import io
import threading
import uuid

from flask import Flask, render_template, request, jsonify, send_file, redirect, url_for

from seo_crawler import crawl_site, MAX_PAGES_DEFAULT

app = Flask(__name__)

# In-memory job store: {job_id: {"status": ..., "progress": ..., "results": [...]}}
JOBS = {}


def run_crawl_job(job_id, url, max_pages):
    def progress_cb(done, total, current_url):
        JOBS[job_id]["progress"] = {"done": done, "total": total, "current_url": current_url}

    try:
        results = crawl_site(url, max_pages=max_pages, progress_cb=progress_cb)
        JOBS[job_id]["results"] = results
        JOBS[job_id]["status"] = "done"
    except Exception as e:
        JOBS[job_id]["status"] = "error"
        JOBS[job_id]["error"] = str(e)


@app.route("/", methods=["GET"])
def index():
    return render_template("index.html")


@app.route("/start-crawl", methods=["POST"])
def start_crawl():
    url = request.form.get("url", "").strip()
    max_pages = int(request.form.get("max_pages", MAX_PAGES_DEFAULT))
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    job_id = str(uuid.uuid4())
    JOBS[job_id] = {"status": "running", "progress": {"done": 0, "total": max_pages, "current_url": url}, "url": url}
    t = threading.Thread(target=run_crawl_job, args=(job_id, url, max_pages), daemon=True)
    t.start()
    return redirect(url_for("results", job_id=job_id))


@app.route("/status/<job_id>")
def status(job_id):
    job = JOBS.get(job_id)
    if not job:
        return jsonify({"status": "not_found"}), 404
    return jsonify({
        "status": job["status"],
        "progress": job.get("progress", {}),
    })


@app.route("/results/<job_id>")
def results(job_id):
    job = JOBS.get(job_id)
    if not job:
        return "Job not found", 404
    return render_template("results.html", job_id=job_id, url=job["url"])


@app.route("/results-data/<job_id>")
def results_data(job_id):
    job = JOBS.get(job_id)
    if not job or job["status"] != "done":
        return jsonify({"status": job["status"] if job else "not_found"})

    pages = []
    summary = {"critical": 0, "warning": 0, "info": 0, "total_pages": len(job["results"])}
    for p in job["results"]:
        for issue in p.issues:
            summary[issue["severity"]] += 1
        pages.append({
            "url": p.url,
            "status_code": p.status_code,
            "render_mode": p.render_mode,
            "title": p.title,
            "word_count": p.word_count,
            "load_time_ms": p.load_time_ms,
            "issue_count": len(p.issues),
            "issues": p.issues,
        })
    return jsonify({"status": "done", "summary": summary, "pages": pages})


@app.route("/export/<job_id>")
def export_csv(job_id):
    """
    Export CSV. Optional query params:
      ?category=on-page|technical   (filter by issue category)
      ?severity=critical|warning|info
    Default: all issues, all pages.
    """
    job = JOBS.get(job_id)
    if not job or job["status"] != "done":
        return "Results not ready", 400

    category_filter = request.args.get("category")
    severity_filter = request.args.get("severity")

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Page URL", "Status Code", "Render Mode", "Issue Category", "Severity", "Issue Description"])

    for p in job["results"]:
        if not p.issues:
            continue
        for issue in p.issues:
            if category_filter and issue["category"] != category_filter:
                continue
            if severity_filter and issue["severity"] != severity_filter:
                continue
            writer.writerow([p.url, p.status_code, p.render_mode,
                              issue["category"], issue["severity"], issue["message"]])

    output.seek(0)
    filename = f"seo-issues-{job_id[:8]}.csv"
    return send_file(
        io.BytesIO(output.getvalue().encode("utf-8")),
        mimetype="text/csv",
        as_attachment=True,
        download_name=filename,
    )


if __name__ == "__main__":
    app.run(debug=True, port=5000)
