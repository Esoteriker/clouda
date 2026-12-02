"""Ownership: a project, a job and a profile can be used by its owner and by administrators - nobody else.

Everything in the other API tests runs as the administrator, which can reach everything; these tests use two
ordinary users, alice and bob, so that "somebody else's" is really somebody else's.

Rules being tested:
* somebody else's project / job / profile is answered exactly like one that does not exist (404), so ids cannot be probed
* naming another user (``?userId=``, ``/user/{id}`` lists, the ``userId`` of ``openJob``) is a 403
* a refused request changes nothing and never reaches the tools service
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx
import pytest_asyncio

from tests.conftest import ROOT_ID, Ctx, api, running_app

DESIGN = {"version": "v1", "elements": {"ring-1": {"type": "ring"}}, "settings": {"unit": "um"}}
SVG = "<svg xmlns='http://www.w3.org/2000/svg'></svg>"


@dataclass
class World:
    ctx: Ctx
    admin: httpx.AsyncClient  # root, logged in
    alice: httpx.AsyncClient
    bob: httpx.AsyncClient
    alice_id: str
    bob_id: str
    alice_project: str  # alice's project, IDLE, with a design and one finished job
    alice_job: str
    bob_project: str


async def _session(ctx: Ctx, email: str, password: str) -> httpx.AsyncClient:
    client = await ctx.new_client()
    response = await client.post(api("/api/auth/login"), json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return client


@pytest_asyncio.fixture
async def world(admin: Ctx) -> World:
    alice_id = await admin.create_user("alice@x.com", "alice-pw", username="Alice")
    bob_id = await admin.create_user("bob@x.com", "bob-pw", username="Bob")
    alice = await _session(admin, "alice@x.com", "alice-pw")
    bob = await _session(admin, "bob@x.com", "bob-pw")

    # alice works the way the frontend does: create, save, run a tool
    created = await alice.post(api("/api/projects/create-project"), params={"userId": alice_id})
    alice_project = created.json()["projectId"]
    await alice.post(
        api("/api/projects/save-project"),
        json={"projectId": alice_project, "name": "Alice ring", "type": "WRONoc", "designJsonData": DESIGN},
    )
    started = await alice.post(
        api("/api/jobs/openJob/xtalk"), json={"userId": alice_id, "projectId": alice_project}
    )
    assert started.status_code == 200, started.text
    alice_job = started.json()["jobId"]
    await admin.finish_job(alice_job)

    bob_project = (await bob.post(api("/api/projects/create-project"), params={"userId": bob_id})).json()["projectId"]
    await bob.post(api("/api/projects/save-project"), json={"projectId": bob_project, "name": "Bob mesh", "type": "x"})
    admin.tools.calls.clear()  # from here on: which requests reach the tools service?
    return World(admin, admin.client, alice, bob, alice_id, bob_id, alice_project, alice_job, bob_project)


def tool_calls(w: World) -> list[str]:
    return [f"{c.method} {c.url.path}" for c in w.ctx.tools.calls]


# ---------------------------------------------------------------------------------------- projects
async def test_nobody_else_can_use_my_project(world: World):
    w, pid = world, world.alice_project
    snapshot = (await w.alice.get(api(f"/api/projects/{pid}"))).json()

    attempts = {
        "read": await w.bob.get(api(f"/api/projects/{pid}")),
        "save": await w.bob.post(
            api("/api/projects/save-project"),
            json={"projectId": pid, "name": "hijacked", "designJsonData": {"elements": {}}},
        ),
        "delta-save": await w.bob.post(
            api("/api/projects/delta-save-project"),
            json={"projectId": pid, "elementsRootData": {"deleteIds": ["ring-1"]}},
        ),
        "rename": await w.bob.put(api(f"/api/projects/{pid}/rename"), params={"newName": "hijacked"}),
        "copy": await w.bob.post(api("/api/projects/copy"), params={"projectId": pid}),
        "reboot": await w.bob.post(api(f"/api/projects/{pid}/reboot")),
        "delete": await w.bob.delete(api("/api/projects/delete"), params={"projectId": pid}),
    }
    for name, response in attempts.items():
        assert response.status_code == 404, (name, response.text)
        assert response.json()["message"].startswith("Project not found"), name
    # indistinguishable from an id that does not exist
    ghost = await w.bob.get(api("/api/projects/does-not-exist"))
    assert (ghost.status_code, set(ghost.json())) == (attempts["read"].status_code, set(attempts["read"].json()))

    # nothing changed, nothing was created
    assert (await w.alice.get(api(f"/api/projects/{pid}"))).json() == snapshot
    assert [p["id"] for p in (await w.alice.get(api(f"/api/projects/user/{w.alice_id}"))).json()] == [pid]
    assert [p["id"] for p in (await w.bob.get(api(f"/api/projects/user/{w.bob_id}"))).json()] == [w.bob_project]


async def test_lists_and_creation_are_limited_to_oneself(world: World):
    w = world
    for response in (
        await w.bob.get(api(f"/api/projects/user/{w.alice_id}")),
        await w.bob.get(api(f"/api/jobs/user/{w.alice_id}/jobs")),
        await w.bob.post(api("/api/projects/create-project"), params={"userId": w.alice_id}),
    ):
        assert response.status_code == 403, response.text
        assert response.json()["message"] == "Access Denied"
    assert len((await w.alice.get(api(f"/api/projects/user/{w.alice_id}"))).json()) == 1  # nothing was planted

    own = await w.bob.post(api("/api/projects/create-project"), params={"userId": w.bob_id})
    assert own.status_code == 200
    assert len((await w.bob.get(api(f"/api/projects/user/{w.bob_id}"))).json()) == 2


async def test_an_ordinary_owner_can_do_everything_with_their_own_project_and_jobs(world: World):
    """No regression for normal users: the whole lifecycle, as a non-administrator."""
    w, me = world, world.alice

    pid = (await me.post(api("/api/projects/create-project"), params={"userId": w.alice_id})).json()["projectId"]
    assert (await me.post(api("/api/projects/save-project"), json={"projectId": pid, "name": "Mine", "type": "T", "designJsonData": DESIGN})).status_code == 200
    delta = {"projectId": pid, "elementsRootData": {"add": [{"ring-2": {"type": "ring"}}], "deleteIds": ["ring-1"]}}
    assert (await me.post(api("/api/projects/delta-save-project"), json=delta)).status_code == 200
    assert (await me.put(api(f"/api/projects/{pid}/rename"), params={"newName": "Renamed"})).status_code == 200
    project = (await me.get(api(f"/api/projects/{pid}"))).json()
    assert project["name"] == "Renamed" and set(project["designJsonData"]["elements"]) == {"ring-2"}
    assert [p["id"] for p in (await me.get(api(f"/api/projects/user/{w.alice_id}"), params={"search": "renamed"})).json()] == [pid]

    copy = (await me.post(api("/api/projects/copy"), params={"projectId": pid})).json()
    assert copy["userId"] == w.alice_id and copy["name"] == "Renamed - Copy"
    assert (await me.delete(api("/api/projects/delete"), params={"projectId": copy["id"]})).status_code == 200

    job = (await me.post(api("/api/jobs/openJob/xtalk"), json={"userId": w.alice_id, "projectId": pid})).json()["jobId"]
    assert (await me.post(api(f"/api/projects/{pid}/reboot"))).status_code == 200  # "rerun": back to IDLE
    assert (await me.get(api(f"/api/jobs/{job}"))).json()["userId"] == w.alice_id
    assert [j["id"] for j in (await me.get(api(f"/api/jobs/project/{pid}/jobs"))).json()] == [job]
    assert job in [j["id"] for j in (await me.get(api(f"/api/jobs/user/{w.alice_id}/jobs"))).json()]
    await w.ctx.finish_job(job)
    assert (await me.delete(api("/api/jobs/delete"), params={"jobId": job})).status_code == 200
    assert (await me.delete(api("/api/projects/delete"), params={"projectId": pid})).status_code == 200


async def test_an_administrator_can_manage_any_project(world: World):
    w, pid = world, world.alice_project
    assert (await w.admin.get(api(f"/api/projects/{pid}"))).status_code == 200
    assert [p["id"] for p in (await w.admin.get(api(f"/api/projects/user/{w.alice_id}"))).json()] == [pid]
    assert (await w.admin.put(api(f"/api/projects/{pid}/rename"), params={"newName": "Fixed by admin"})).status_code == 200
    copy = (await w.admin.post(api("/api/projects/copy"), params={"projectId": pid})).json()
    assert copy["userId"] == w.alice_id  # the copy belongs to the original's owner, not to the administrator
    assert (await w.admin.delete(api("/api/projects/delete"), params={"projectId": copy["id"]})).status_code == 200
    created = await w.admin.post(api("/api/projects/create-project"), params={"userId": w.bob_id})
    assert created.status_code == 200
    assert created.json()["projectId"] in [p["id"] for p in (await w.bob.get(api(f"/api/projects/user/{w.bob_id}"))).json()]


# ---------------------------------------------------------------------------------------- jobs
async def test_nobody_else_can_see_or_delete_my_job(world: World):
    w, job = world, world.alice_job
    attempts = {
        "read": await w.bob.get(api(f"/api/jobs/{job}")),
        "delete": await w.bob.delete(api("/api/jobs/delete"), params={"jobId": job}),
        "jobInfo": await w.bob.get(api("/api/jobs/jobInfo/xtalk"), params={"jobId": job}),
        "svg preview": await w.bob.get(api("/api/jobs/output/svg/preview"), params={"jobId": job}),
        "svg download": await w.bob.get(api("/api/jobs/output/svg/download"), params={"jobId": job}),
    }
    for name, response in attempts.items():
        assert response.status_code == 404, (name, response.text)
        assert response.json()["message"] == f"Job not found: {job}", name
    assert tool_calls(w) == []  # the tools service was not asked anything on bob's behalf

    # the project's job list is empty for him - the same as for a project that does not exist
    assert (await w.bob.get(api(f"/api/jobs/project/{w.alice_project}/jobs"))).json() == []
    assert (await w.bob.get(api("/api/jobs/project/does-not-exist/jobs"))).json() == []
    assert w.alice_job in [j["id"] for j in (await w.alice.get(api(f"/api/jobs/project/{w.alice_project}/jobs"))).json()]

    # still there, still hers
    assert (await w.alice.get(api(f"/api/jobs/{job}"))).json()["status"] == "TERMINATED"


async def test_the_owner_and_administrators_can_reach_a_job(world: World):
    w, job = world, world.alice_job
    w.ctx.tools.routes["GET /xtalk/jobInfo"] = httpx.Response(200, json={"status": "finished"})
    for who in (w.alice, w.admin):
        assert (await who.get(api(f"/api/jobs/{job}"))).status_code == 200
        info = await who.get(api("/api/jobs/jobInfo/xtalk"), params={"jobId": job})
        assert info.status_code == 200 and info.json()["rawData"] == {"status": "finished"}
        # an xtalk job has no SVG: the request got past the ownership check and failed on its own merits
        svg = await who.get(api("/api/jobs/output/svg/preview"), params={"jobId": job})
        assert svg.status_code == 400 and svg.json()["message"] == "Client does not support SVG download"


async def test_svg_output_follows_the_same_rule(world: World):
    w = world
    pid = (await w.alice.post(api("/api/projects/create-project"), params={"userId": w.alice_id})).json()["projectId"]
    job = (await w.alice.post(api("/api/jobs/openJob/p2"), json={"userId": w.alice_id, "projectId": pid})).json()["jobId"]
    w.ctx.tools.routes["GET /p2/jobInfo"] = httpx.Response(200, json={"finishedInfo": {"output": {"svg": SVG}}})

    for path in ("preview", "download"):
        owner = await w.alice.get(api(f"/api/jobs/output/svg/{path}"), params={"jobId": job})
        assert owner.status_code == 200 and owner.content.decode() == SVG
        assert (await w.admin.get(api(f"/api/jobs/output/svg/{path}"), params={"jobId": job})).status_code == 200
        assert (await w.bob.get(api(f"/api/jobs/output/svg/{path}"), params={"jobId": job})).status_code == 404


async def test_starting_a_job_needs_a_login_and_ones_own_project(world: World):
    w = world
    body = {"userId": w.alice_id, "projectId": w.alice_project}

    anonymous = await (await w.ctx.new_client()).post(api("/api/jobs/openJob/xtalk"), json=body)
    assert anonymous.status_code == 401

    # bob cannot start anything on alice's project, whoever he claims to be
    for claimed in (w.alice_id, w.bob_id):
        stolen = await w.bob.post(api("/api/jobs/openJob/xtalk"), json={"userId": claimed, "projectId": w.alice_project})
        assert stolen.status_code == 404 and stolen.json()["message"] == f"Project not found: {w.alice_project}"

    # alice cannot start a job in somebody else's name (the user is billed and notified)
    in_his_name = await w.alice.post(
        api("/api/jobs/openJob/xtalk"), json={"userId": w.bob_id, "projectId": w.alice_project}
    )
    assert in_his_name.status_code == 403 and in_his_name.json()["message"] == "Access Denied"

    assert tool_calls(w) == []  # none of the refused requests reached the tools service ...
    project = (await w.alice.get(api(f"/api/projects/{w.alice_project}"))).json()
    assert project["status"] == "IDLE"  # ... and none of them touched the project

    assert (await w.alice.post(api("/api/jobs/openJob/xtalk"), json=body)).status_code == 200  # the real owner can


async def test_an_administrator_can_start_jobs_and_the_owner_still_manages_them(world: World):
    w = world
    started = await w.admin.post(
        api("/api/jobs/openJob/xtalk"), json={"userId": ROOT_ID, "projectId": w.alice_project}
    )
    assert started.status_code == 200
    job = started.json()["jobId"]

    # alice did not start it but it runs on her project, so it is hers to see and clean up
    assert (await w.alice.get(api(f"/api/jobs/{job}"))).json()["userId"] == ROOT_ID
    assert job in [j["id"] for j in (await w.alice.get(api(f"/api/jobs/project/{w.alice_project}/jobs"))).json()]
    assert (await w.bob.get(api(f"/api/jobs/{job}"))).status_code == 404

    await w.ctx.finish_job(job)
    assert (await w.alice.delete(api("/api/jobs/delete"), params={"jobId": job})).status_code == 200

    # an administrator may also name another user as the job's user
    as_alice = await w.admin.post(
        api("/api/jobs/openJob/xtalk"), json={"userId": w.alice_id, "projectId": w.alice_project}
    )
    assert as_alice.status_code == 200
    assert (await w.alice.get(api(f"/api/jobs/{as_alice.json()['jobId']}"))).json()["userId"] == w.alice_id


# ---------------------------------------------------------------------------------------- profiles
async def test_profiles_are_private(world: World):
    w = world
    own_before = (await w.alice.get(api(f"/api/auth/{w.alice_id}/profile"))).json()
    assert own_before == {"autoSave": 10}

    read = await w.bob.get(api(f"/api/auth/{w.alice_id}/profile"))
    write = await w.bob.put(api(f"/api/auth/{w.alice_id}/update-profile"), json={"autoSaveTime": 1, "evil": True})
    ghost = await w.bob.get(api("/api/auth/does-not-exist/profile"))
    assert (read.status_code, write.status_code, ghost.status_code) == (404, 404, 404)
    assert read.json()["message"] == f"User not found with id: {w.alice_id}"
    assert (await w.alice.get(api(f"/api/auth/{w.alice_id}/profile"))).json() == own_before  # untouched

    # ... but one's own is fine, and so is an administrator
    assert (await w.alice.put(api(f"/api/auth/{w.alice_id}/update-profile"), json={"autoSaveTime": 50})).status_code == 200
    assert (await w.alice.get(api(f"/api/auth/{w.alice_id}/profile"))).json() == {"autoSave": 10, "autoSaveTime": 50}
    assert (await w.admin.get(api(f"/api/auth/{w.alice_id}/profile"))).json() == {"autoSave": 10, "autoSaveTime": 50}
    assert (await w.admin.put(api(f"/api/auth/{w.bob_id}/update-profile"), json={"theme": "dark"})).status_code == 200
    assert (await w.bob.get(api(f"/api/auth/{w.bob_id}/profile"))).json() == {"autoSave": 10, "theme": "dark"}


# ---------------------------------------------------------------------------------------- roles
async def test_a_role_change_applies_to_the_running_session_immediately(world: World):
    w, pid = world, world.alice_project
    assert (await w.bob.get(api(f"/api/projects/{pid}"))).status_code == 404

    promote = await w.admin.put(api(f"/api/auth/users/{w.bob_id}/role"), json={"role": "ADMIN"})
    assert promote.status_code == 200
    assert (await w.bob.get(api(f"/api/projects/{pid}"))).status_code == 200  # same cookie, no new login

    await w.admin.put(api(f"/api/auth/users/{w.bob_id}/role"), json={"role": "GUEST"})
    assert (await w.bob.get(api(f"/api/projects/{pid}"))).status_code == 404


# ---------------------------------------------------------------------------------------- log stream
async def _stream_world(ctx: Ctx) -> tuple[httpx.AsyncClient, httpx.AsyncClient, httpx.AsyncClient, str]:
    """alice (with a running job), bob, and the logged-in administrator."""
    alice_id = await ctx.create_user("alice@x.com", "alice-pw")
    await ctx.create_user("bob@x.com", "bob-pw")
    alice = await _session(ctx, "alice@x.com", "alice-pw")
    bob = await _session(ctx, "bob@x.com", "bob-pw")
    await ctx.login()
    project = (await alice.post(api("/api/projects/create-project"), params={"userId": alice_id})).json()["projectId"]
    job = (await alice.post(api("/api/jobs/openJob/xtalk"), json={"userId": alice_id, "projectId": project})).json()["jobId"]
    return alice, bob, ctx.client, job


async def test_the_log_stream_is_public_by_default(tmp_path):
    """The frontend's EventSource cannot refresh the access token, so a login is opt-in (see the README)."""
    async with running_app(tmp_path, sse_timeout_seconds=1) as ctx:
        _, _, _, job = await _stream_world(ctx)
        anonymous = await ctx.new_client()
        for job_id in (job, "an-id-nobody-has"):
            response = await anonymous.get(api(f"/api/jobs/{job_id}/logs/stream"))
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")


async def test_the_log_stream_can_be_made_to_require_a_login_and_ownership(tmp_path):
    (tmp_path / "strict").mkdir()
    async with running_app(tmp_path / "strict", log_stream_requires_login=True, sse_timeout_seconds=1) as ctx:
        alice, bob, admin, job = await _stream_world(ctx)
        url = api(f"/api/jobs/{job}/logs/stream")

        assert (await (await ctx.new_client()).get(url)).status_code == 401
        garbage = await (await ctx.new_client()).get(url, headers={"Authorization": "Bearer not.a.jwt"})
        assert garbage.status_code == 403
        assert (await bob.get(url)).status_code == 404  # somebody else's job
        assert (await alice.get(api("/api/jobs/an-id-nobody-has/logs/stream"))).status_code == 404

        for allowed in (alice, admin):
            response = await allowed.get(url, headers={"Last-Event-ID": "0"})
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
