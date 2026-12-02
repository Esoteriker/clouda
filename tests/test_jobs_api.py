from __future__ import annotations

import json

import httpx

from app.schemas.log import GelfLogEntry
from tests.conftest import ROOT_EMAIL, ROOT_ID, Ctx, api

ENVELOPE_KEYS = {"code", "message", "timestamp"}
DESIGN = {"version": "v1", "elements": {"a": {"k": 1}}, "settings": {"s": 1}}
OPEN = "/api/jobs/openJob"


async def _open(admin: Ctx, project_id: str, tool: str = "xtalk", user_id: str = ROOT_ID) -> httpx.Response:
    return await admin.client.post(api(f"{OPEN}/{tool}"), json={"userId": user_id, "projectId": project_id})


async def _get_job(admin: Ctx, job_id: str) -> dict:
    response = await admin.client.get(api(f"/api/jobs/{job_id}"))
    assert response.status_code == 200, response.text
    return response.json()


def _tool_error(status: int, **kwargs):
    return httpx.Response(status, **kwargs)


# ---------------------------------------------------------------------------------------- open job
async def test_open_job_calls_the_tool_and_records_the_job(admin: Ctx):
    project_id = await admin.create_project(name="Ring", design=DESIGN)

    response = await _open(admin, project_id)
    assert response.status_code == 200
    assert response.json() == {"message": "Job start successful", "jobId": "xtalk-job-1"}

    # what was sent to the tools service
    call = admin.tools.calls[0]
    assert call.method == "POST" and str(call.url) == "http://tools.test/xtalk/openJob"
    assert call.headers["user-agent"] == "curl/7.64.1"
    assert call.headers["accept"] == "application/json" and call.headers["content-type"] == "application/json"
    expected_input = {"input": {"onocsSchematic": {**DESIGN, "libraries": None}}}
    assert admin.tools.body_of(0) == expected_input

    # database state
    assert (await admin.get_project(project_id))["status"] == "BUSY"
    job = await _get_job(admin, "xtalk-job-1")
    assert set(job) == {"id", "userId", "projectId", "type", "status", "finishedAt", "excutedAt", "jobInput"}
    assert job["status"] == "RUNNING" and job["type"] == "xtalk"
    assert job["userId"] == ROOT_ID and job["projectId"] == project_id
    assert job["finishedAt"] is None and job["excutedAt"] is not None
    assert job["jobInput"] == expected_input

    # the owner is told, and log buffering for the job has started
    await admin.settle()
    [mail] = admin.mailbox.to(ROOT_EMAIL)
    assert mail["Subject"] == "Job Started"
    assert "https://clouda.test/login" in admin.mailbox.html_of(mail)
    assert admin.services.log_registry.append("xtalk-job-1", GelfLogEntry(message="first")) == 1


async def test_each_tool_is_called_on_its_own_path(admin: Ctx):
    for tool in ("xtalk", "bw-opt", "p2"):
        project_id = await admin.create_project()
        assert (await _open(admin, project_id, tool)).status_code == 200
    assert [str(c.url) for c in admin.tools.calls] == [f"http://tools.test/{t}/openJob" for t in ("xtalk", "bw-opt", "p2")]


async def test_open_job_needs_a_login(admin: Ctx):
    """Starting a job needs a login; the frontend always calls it with the session."""
    project_id = await admin.create_project()
    anon = await admin.new_client()
    response = await anon.post(api(f"{OPEN}/xtalk"), json={"userId": ROOT_ID, "projectId": project_id})
    assert response.status_code == 401
    assert admin.tools.calls == []  # the tools service was never bothered
    assert (await admin.get_project(project_id))["status"] == "IDLE"


async def test_unknown_tool_is_a_plain_400(admin: Ctx):
    project_id = await admin.create_project()
    response = await _open(admin, project_id, "nope")
    assert response.status_code == 400
    assert response.json() == {"message": "Unknown tool type: nope"}
    assert admin.tools.calls == []
    assert (await admin.get_project(project_id))["status"] == "IDLE"


async def test_busy_project_cannot_start_a_second_job(admin: Ctx):
    project_id = await admin.create_project()
    await _open(admin, project_id)
    response = await _open(admin, project_id)
    assert response.status_code == 400
    assert response.json() == {"message": "Project is in progress, cannot open job"}
    assert len(admin.tools.calls) == 1  # the tool was not bothered again
    assert (await admin.get_project(project_id))["status"] == "BUSY"  # and the running job still owns the project


async def test_open_job_validates_its_input(admin: Ctx):
    project_id = await admin.create_project()
    assert (await _open(admin, "ghost")).status_code == 404
    assert (await _open(admin, project_id, user_id="ghost")).status_code == 404
    assert (await admin.client.post(api(f"{OPEN}/xtalk"), json={"projectId": project_id})).status_code == 400
    assert (await admin.client.post(api(f"{OPEN}/xtalk"), json={"userId": "", "projectId": project_id})).status_code == 400
    assert admin.tools.calls == []
    assert (await admin.get_project(project_id))["status"] == "IDLE"


async def test_tool_error_with_payload_is_passed_through_and_project_is_released(admin: Ctx):
    project_id = await admin.create_project()
    body = {"message": "Invalid schematic", "payload": {"type": "ValidationError", "details": ["no elements"]}}
    admin.tools.routes["POST /xtalk/openJob"] = _tool_error(422, json=body)

    response = await _open(admin, project_id)
    assert response.status_code == 422
    assert response.json() == body
    assert (await admin.get_project(project_id))["status"] == "IDLE"
    assert (await admin.client.get(api(f"/api/jobs/project/{project_id}/jobs"))).json() == []  # no job was recorded


async def test_tool_error_without_payload_is_wrapped(admin: Ctx):
    project_id = await admin.create_project()

    admin.tools.routes["POST /xtalk/openJob"] = _tool_error(400, json={"error": "bad design"})
    wrapped = await _open(admin, project_id)
    assert wrapped.status_code == 400
    assert wrapped.json()["message"] == "Job start failed"
    assert wrapped.json()["payload"]["type"] == "DownstreamError"
    assert json.loads(wrapped.json()["payload"]["details"]) == {"error": "bad design"}

    admin.tools.routes["POST /xtalk/openJob"] = _tool_error(503, text="Service unavailable")
    text = await _open(admin, project_id)
    assert text.status_code == 503
    assert text.json() == {
        "message": "Job start failed",
        "payload": {"type": "DownstreamError", "details": "Service unavailable"},
    }

    admin.tools.routes["POST /xtalk/openJob"] = _tool_error(502)  # no body at all
    empty = await _open(admin, project_id)
    assert empty.status_code == 502 and "502" in empty.json()["payload"]["details"]
    assert (await admin.get_project(project_id))["status"] == "IDLE"


async def test_unreachable_tools_service_is_a_502(admin: Ctx):
    project_id = await admin.create_project()

    def refuse(request: httpx.Request):
        raise httpx.ConnectError("connection refused", request=request)

    admin.tools.routes["POST /xtalk/openJob"] = refuse
    response = await _open(admin, project_id)
    assert response.status_code == 502
    assert response.json() == {
        "message": "Cannot connect to tools service",
        "payload": {"type": "ConnectError", "details": "connection refused"},
    }
    assert (await admin.get_project(project_id))["status"] == "IDLE"


async def test_empty_answer_from_the_tool_is_a_502_and_releases_the_project(admin: Ctx):
    project_id = await admin.create_project()
    admin.tools.routes["POST /xtalk/openJob"] = httpx.Response(200, text="")
    response = await _open(admin, project_id)
    assert response.status_code == 502 and set(response.json()) == ENVELOPE_KEYS
    assert (await admin.get_project(project_id))["status"] == "IDLE"


async def test_a_bare_job_id_body_is_accepted(admin: Ctx):
    project_id = await admin.create_project()
    admin.tools.routes["POST /xtalk/openJob"] = httpx.Response(200, text="plain-id-42")
    assert (await _open(admin, project_id)).json()["jobId"] == "plain-id-42"


async def test_own_failure_after_the_tool_started_does_not_leave_the_project_busy(admin: Ctx):
    """A duplicate job id makes the database insert fail *after* the tool accepted the job."""
    project_id = await admin.create_project()
    admin.tools.routes["POST /xtalk/openJob"] = httpx.Response(200, json={"jobId": "same-id"})
    first = await _open(admin, project_id)
    assert first.status_code == 200
    await admin.finish_job("same-id")  # project is IDLE again

    second = await _open(admin, project_id)
    assert second.status_code == 500
    assert second.json()["message"] == "Server error: database operation failed"  # no SQL leaks to the client
    assert (await admin.get_project(project_id))["status"] == "IDLE"


# ---------------------------------------------------------------------------------------- jobInfo
async def _a_job(admin: Ctx, tool: str = "xtalk") -> str:
    return await admin.open_job(await admin.create_project(), tool)


async def test_job_info_returns_the_parsed_tool_answer(admin: Ctx):
    job_id = await _a_job(admin)
    info = {"status": "running", "progress": 0.5, "finishedInfo": None}
    admin.tools.routes["GET /xtalk/jobInfo"] = httpx.Response(200, json=info)
    response = await admin.client.get(api("/api/jobs/jobInfo/xtalk"), params={"jobId": job_id})
    assert response.status_code == 200
    assert response.json() == {"message": "Job info fetched successfully", "rawData": info}
    assert admin.tools.calls[-1].url.params["jobId"] == job_id


async def test_job_info_edge_cases(admin: Ctx):
    job_id = await _a_job(admin)
    admin.tools.routes["GET /xtalk/jobInfo"] = httpx.Response(200, text="not json at all")
    text = await admin.client.get(api("/api/jobs/jobInfo/xtalk"), params={"jobId": job_id})
    assert text.json()["rawData"] == "not json at all"

    admin.tools.routes["GET /xtalk/jobInfo"] = httpx.Response(200, text="")
    empty = await admin.client.get(api("/api/jobs/jobInfo/xtalk"), params={"jobId": job_id})
    assert empty.json()["rawData"] == {"hint": "No job info received from tool service"}

    unknown = await admin.client.get(api("/api/jobs/jobInfo/nope"), params={"jobId": job_id})
    assert unknown.status_code == 400 and unknown.json() == {"message": "Unknown tool type: nope"}

    assert (await admin.client.get(api("/api/jobs/jobInfo/xtalk"))).status_code == 400  # jobId is required
    ghost = await admin.client.get(api("/api/jobs/jobInfo/xtalk"), params={"jobId": "no-such-job"})
    assert ghost.status_code == 404 and ghost.json()["message"] == "Job not found: no-such-job"


async def test_job_info_errors_are_always_a_502(admin: Ctx):
    job_id = await _a_job(admin)
    admin.tools.routes["GET /xtalk/jobInfo"] = httpx.Response(404, json={"error": "no such job"})
    response = await admin.client.get(api("/api/jobs/jobInfo/xtalk"), params={"jobId": job_id})
    assert response.status_code == 502
    assert response.json()["message"] == "Failed to fetch job info"
    assert response.json()["payload"]["type"] == "DownstreamError"


# ---------------------------------------------------------------------------------------- listing
async def _scenario(admin: Ctx) -> dict[str, str]:
    """Two projects, two users, four jobs. Returns ids by name."""
    guest_id = await admin.create_user("guest@x.com", username="Guest")
    ring = await admin.create_project(name="Ring", type="WRONoc")
    mesh = await admin.create_project(name="Mesh", type="Chiplets")

    j1 = await admin.open_job(ring, "xtalk")  # root, finished ok
    await admin.finish_job(j1)
    j2 = await admin.open_job(ring, "bw-opt")  # root, finished with failure
    await admin.finish_job(j2, failed=True)
    j3 = await admin.open_job(mesh, "xtalk")  # root, still running
    j4 = await admin.open_job(ring, "p2", user_id=guest_id)  # guest, still running
    return {"guest": guest_id, "ring": ring, "mesh": mesh, "j1": j1, "j2": j2, "j3": j3, "j4": j4}


async def test_jobs_of_a_project_include_the_owner_email(admin: Ctx):
    s = await _scenario(admin)
    response = await admin.client.get(
        api(f"/api/jobs/project/{s['ring']}/jobs"), params={"sortBy": "excutedAt", "sortDirection": "ASC"}
    )
    assert response.status_code == 200
    items = response.json()
    assert [j["id"] for j in items] == [s["j1"], s["j2"], s["j4"]]
    assert set(items[0]) == {"id", "userId", "userEmail", "type", "status", "finishedAt", "excutedAt"}
    assert [j["userEmail"] for j in items] == [ROOT_EMAIL, ROOT_EMAIL, "guest@x.com"]
    assert [j["status"] for j in items] == ["TERMINATED", "FAILED", "RUNNING"]
    assert [j["type"] for j in items] == ["xtalk", "bw-opt", "p2"]


async def test_jobs_of_a_user_include_the_project(admin: Ctx):
    s = await _scenario(admin)
    response = await admin.client.get(
        api(f"/api/jobs/user/{ROOT_ID}/jobs"), params={"sortBy": "excutedAt", "sortDirection": "DESC"}
    )
    items = response.json()
    assert [j["id"] for j in items] == [s["j3"], s["j2"], s["j1"]]  # newest first, the guest's job is not here
    assert set(items[0]) == {"id", "projectId", "projectName", "projectType", "type", "status", "finishedAt", "excutedAt"}
    assert (items[0]["projectName"], items[0]["projectType"]) == ("Mesh", "Chiplets")
    assert (items[1]["projectName"], items[1]["projectType"]) == ("Ring", "WRONoc")
    assert items[0]["finishedAt"] is None and items[1]["finishedAt"] is not None


async def test_job_filters(admin: Ctx):
    s = await _scenario(admin)
    url = api(f"/api/jobs/user/{ROOT_ID}/jobs")

    async def ids(**params) -> set[str]:
        response = await admin.client.get(url, params=params)
        assert response.status_code == 200, response.text
        return {j["id"] for j in response.json()}

    assert await ids(status="FAILED") == {s["j2"]}
    assert await ids(status="running") == {s["j3"]}
    assert await ids(type="xtalk") == {s["j1"], s["j3"]}  # Spring compared the entity name here and never matched
    assert await ids(type="bw-opt") == {s["j2"]}
    assert await ids(search="RING") == {s["j1"], s["j2"]}  # project name, case-insensitive
    assert await ids(search="bw") == {s["j2"]}  # job type
    assert await ids(search="mesh") == {s["j3"]}
    assert await ids(search="zzz") == set()
    assert await ids(status="", type="", search="") == {s["j1"], s["j2"], s["j3"]}

    finished = (await _get_job(admin, s["j1"]))["finishedAt"]
    assert await ids(finishedAfter=finished) == {s["j2"]}  # strictly later; unfinished jobs never match
    assert await ids(finishedBefore="2999-01-01T00:00:00") == {s["j1"], s["j2"]}
    executed = (await _get_job(admin, s["j2"]))["excutedAt"]
    assert await ids(executedAfter=executed) == {s["j3"]}
    assert await ids(executedBefore=executed) == {s["j1"]}

    bad = await admin.client.get(url, params={"status": "WEIRD"})
    assert bad.status_code == 400


async def test_job_paging_and_sorting(admin: Ctx):
    s = await _scenario(admin)
    url = api(f"/api/jobs/user/{ROOT_ID}/jobs")
    page = await admin.client.get(url, params={"sortBy": "excutedAt", "sortDirection": "ASC", "page": 2, "size": 2})
    assert [j["id"] for j in page.json()] == [s["j3"]]
    by_status = await admin.client.get(url, params={"sortBy": "status", "sortDirection": "ASC"})
    assert [j["status"] for j in by_status.json()] == ["FAILED", "RUNNING", "TERMINATED"]
    assert (await admin.client.get(url, params={"sortBy": "nonsense", "sortDirection": "ASC"})).status_code == 400
    for key in ("id", "projectId", "userId", "finishedAt", "excutedAt", "executedAt", "status", "type"):
        assert (await admin.client.get(url, params={"sortBy": key, "sortDirection": "DESC"})).status_code == 200


async def test_job_endpoints_require_authentication(admin: Ctx):
    anon = await admin.new_client()
    for path in ("/api/jobs/x", "/api/jobs/user/u/jobs", "/api/jobs/project/p/jobs", "/api/jobs/jobInfo/xtalk?jobId=x",
                 "/api/jobs/output/svg/preview?jobId=x", "/api/jobs/output/svg/download?jobId=x"):
        assert (await anon.get(api(path))).status_code == 401, path
    assert (await anon.delete(api("/api/jobs/delete"), params={"jobId": "x"})).status_code == 401


async def test_unknown_job_is_404(admin: Ctx):
    response = await admin.client.get(api("/api/jobs/ghost"))
    assert response.status_code == 404 and response.json()["message"] == "Job not found: ghost"


# ---------------------------------------------------------------------------------------- delete
async def test_delete_job_rules(admin: Ctx):
    project_id = await admin.create_project()
    job_id = await admin.open_job(project_id)

    running = await admin.client.delete(api("/api/jobs/delete"), params={"jobId": job_id})
    assert running.status_code == 409 and running.json()["message"] == "Job can not be deleted in progress."

    await admin.finish_job(job_id)
    deleted = await admin.client.delete(api("/api/jobs/delete"), params={"jobId": job_id})
    assert deleted.status_code == 200 and deleted.json() == {"message": "Delete job successful"}
    assert (await admin.client.get(api(f"/api/jobs/{job_id}"))).status_code == 404
    assert admin.services.log_registry.append(job_id, GelfLogEntry(message="late")) == -1  # log state is gone

    assert (await admin.client.delete(api("/api/jobs/delete"), params={"jobId": job_id})).status_code == 404
    assert (await admin.client.delete(api("/api/jobs/delete"))).status_code == 400


# ---------------------------------------------------------------------------------------- finishing a job
async def test_finishing_a_job_releases_the_project_and_notifies_the_owner(admin: Ctx):
    project_id = await admin.create_project()
    job_id = await admin.open_job(project_id, "xtalk")
    before = await admin.get_project(project_id)
    await admin.settle()
    admin.mailbox.messages.clear()

    await admin.finish_job(job_id)

    job = await _get_job(admin, job_id)
    assert job["status"] == "TERMINATED" and job["finishedAt"] is not None
    project = await admin.get_project(project_id)
    assert project["status"] == "IDLE" and project["updatedAt"] > before["updatedAt"]
    [mail] = admin.mailbox.to(ROOT_EMAIL)
    assert mail["Subject"] == "Job Completed"
    assert "https://clouda.test/login" in admin.mailbox.html_of(mail)
    assert len(admin.tools.calls) == 1  # xtalk returns no schematic: nothing more was fetched


async def test_a_failed_job_is_marked_failed_and_sends_the_failure_mail(admin: Ctx):
    project_id = await admin.create_project()
    job_id = await admin.open_job(project_id, "bw-opt")
    await admin.settle()
    admin.mailbox.messages.clear()

    await admin.finish_job(job_id, failed=True)

    assert (await _get_job(admin, job_id))["status"] == "FAILED"
    assert (await admin.get_project(project_id))["status"] == "IDLE"
    [mail] = admin.mailbox.to(ROOT_EMAIL)
    assert mail["Subject"] == "Job Failed"
    assert len(admin.tools.calls) == 1  # a failed run produces no output to fetch


async def test_finishing_is_idempotent(admin: Ctx):
    project_id = await admin.create_project()
    job_id = await admin.open_job(project_id)
    await admin.settle()
    admin.mailbox.messages.clear()

    await admin.finish_job(job_id)
    first = await _get_job(admin, job_id)
    await admin.finish_job(job_id, failed=True)  # a duplicate (or contradictory) exit message

    assert await _get_job(admin, job_id) == first
    assert len(admin.mailbox.messages) == 1


async def test_exit_message_for_an_unknown_job_is_ignored(admin: Ctx):
    await admin.finish_job("never-heard-of-it")  # must not raise
    assert admin.mailbox.messages == []


async def test_a_finished_schematic_tool_replaces_the_project_design(admin: Ctx):
    project_id = await admin.create_project(
        design={"version": "v0", "elements": {"old": 1}, "settings": {"old": 1}, "libraries": {"lib": 1}}
    )
    job_id = await admin.open_job(project_id, "bw-opt")
    optimized = {"elements": {"n1": {"t": 1}, "n2": {"t": 2}}, "settings": {"s": 9}}
    admin.tools.routes["GET /bw-opt/jobInfo"] = httpx.Response(
        200, json={"finishedInfo": {"output": {"schematic": optimized}}}
    )
    before = await admin.get_project(project_id)

    await admin.finish_job(job_id)

    assert admin.tools.calls[-1].url.params["jobId"] == job_id
    project = await admin.get_project(project_id)
    # the whole design is replaced by the tool's output (libraries are not part of it, as in the Spring app)
    assert project["designJsonData"] == {"version": "v1", **optimized, "libraries": None}
    assert project["status"] == "IDLE" and project["updatedAt"] > before["updatedAt"]


async def test_a_broken_tool_output_does_not_undo_the_job_completion(admin: Ctx):
    design = {"version": "v1", "elements": {"keep": 1}}
    project_id = await admin.create_project(design=design)
    job_id = await admin.open_job(project_id, "p2")
    admin.tools.routes["GET /p2/jobInfo"] = httpx.Response(200, json={"finishedInfo": {"output": {}}})  # no schematic

    await admin.finish_job(job_id)

    assert (await _get_job(admin, job_id))["status"] == "TERMINATED"
    project = await admin.get_project(project_id)
    assert project["status"] == "IDLE" and project["designJsonData"]["elements"] == {"keep": 1}


# ---------------------------------------------------------------------------------------- svg
SVG = '<svg xmlns="http://www.w3.org/2000/svg"><text>ü &amp; ö</text></svg>'


async def test_svg_preview_and_download(admin: Ctx):
    project_id = await admin.create_project()
    job_id = await admin.open_job(project_id, "p2")
    admin.tools.routes["GET /p2/jobInfo"] = httpx.Response(
        200, json={"finishedInfo": {"output": {"plots": [{"name": "x"}, {"svg": SVG}]}}}
    )

    preview = await admin.client.get(api("/api/jobs/output/svg/preview"), params={"jobId": job_id})
    assert preview.status_code == 200
    assert preview.headers["content-type"] == "image/svg+xml; charset=UTF-8"
    assert preview.content.decode("utf-8") == SVG

    download = await admin.client.get(api("/api/jobs/output/svg/download"), params={"jobId": job_id})
    assert download.status_code == 200
    assert download.headers["content-type"] == "image/svg+xml; charset=UTF-8"
    assert download.headers["content-disposition"] == f'attachment; filename="{job_id}.svg"'
    assert download.content.decode("utf-8") == SVG

    anon = await admin.new_client()  # the SVG endpoints need a login
    assert (await anon.get(api("/api/jobs/output/svg/preview"), params={"jobId": job_id})).status_code == 401
    assert (await anon.get(api("/api/jobs/output/svg/download"), params={"jobId": job_id})).status_code == 401


async def test_svg_download_filename_is_sanitized(admin: Ctx):
    project_id = await admin.create_project()
    admin.tools.routes["POST /p2/openJob"] = httpx.Response(200, json={"jobId": 'we"ird/id\r\nX: y'})
    job_id = await admin.open_job(project_id, "p2")
    admin.tools.routes["GET /p2/jobInfo"] = httpx.Response(200, json={"svg": SVG})

    download = await admin.client.get(api("/api/jobs/output/svg/download"), params={"jobId": job_id})
    assert download.status_code == 200
    assert download.headers["content-disposition"] == 'attachment; filename="we_ird_id__X__y.svg"'


async def test_svg_error_cases(admin: Ctx):
    project_id = await admin.create_project()
    xtalk_job = await admin.open_job(project_id, "xtalk")
    not_supported = await admin.client.get(api("/api/jobs/output/svg/preview"), params={"jobId": xtalk_job})
    assert not_supported.status_code == 400 and not_supported.json()["message"] == "Client does not support SVG download"

    assert (await admin.client.get(api("/api/jobs/output/svg/preview"), params={"jobId": "ghost"})).status_code == 404

    await admin.finish_job(xtalk_job)
    p2_job = await admin.open_job(project_id, "p2")
    admin.tools.routes["GET /p2/jobInfo"] = httpx.Response(200, json={"finishedInfo": {"output": {}}})
    no_svg = await admin.client.get(api("/api/jobs/output/svg/preview"), params={"jobId": p2_job})
    assert no_svg.status_code == 502 and "svg" in no_svg.json()["message"]

    admin.tools.routes["GET /p2/jobInfo"] = httpx.Response(500, text="boom")
    tool_down = await admin.client.get(api("/api/jobs/output/svg/download"), params={"jobId": p2_job})
    assert tool_down.status_code == 502 and set(tool_down.json()) == ENVELOPE_KEYS
