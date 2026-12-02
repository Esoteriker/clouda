from __future__ import annotations

import json
from datetime import datetime, timedelta, UTC

import pytest

from tests.conftest import ROOT_ID, Ctx, api

EMPTY_DESIGN = {"version": None, "elements": None, "settings": None, "libraries": None}
ENVELOPE_KEYS = {"code", "message", "timestamp"}


# ---------------------------------------------------------------------------------------- create / get
async def test_create_project_and_read_it_back(admin: Ctx):
    created = await admin.client.post(api("/api/projects/create-project"), params={"userId": ROOT_ID})
    assert created.status_code == 200
    project_id = created.json()["projectId"]

    project = await admin.get_project(project_id)
    assert set(project) == {"id", "userId", "name", "type", "status", "createdAt", "updatedAt", "designJsonData"}
    assert project["id"] == project_id and project["userId"] == ROOT_ID
    assert project["name"] is None and project["type"] is None
    assert project["status"] == "IDLE"
    assert project["designJsonData"] == EMPTY_DESIGN  # all four keys, explicit nulls
    assert project["createdAt"] == project["updatedAt"]


async def test_timestamps_are_naive_gmt_plus_one(admin: Ctx):
    project_id = await admin.create_project(name=None, type=None)
    created = datetime.fromisoformat((await admin.get_project(project_id))["createdAt"])
    assert created.tzinfo is None
    expected = datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=1)
    assert abs(created - expected) < timedelta(seconds=30)


async def test_create_requires_user_id(admin: Ctx):
    response = await admin.client.post(api("/api/projects/create-project"))
    assert response.status_code == 400
    assert set(response.json()) == ENVELOPE_KEYS


async def test_unknown_project_is_404(admin: Ctx):
    response = await admin.client.get(api("/api/projects/nope"))
    assert response.status_code == 404
    assert response.json()["message"] == "Project not found: nope"


async def test_every_project_endpoint_requires_authentication(ctx: Ctx):
    anon = await ctx.new_client()
    for method, path in [
        ("POST", "/api/projects/create-project?userId=u"),
        ("POST", "/api/projects/save-project"),
        ("POST", "/api/projects/delta-save-project"),
        ("PUT", "/api/projects/p/rename?newName=x"),
        ("GET", "/api/projects/p"),
        ("GET", "/api/projects/user/u"),
        ("DELETE", "/api/projects/delete?projectId=p"),
        ("POST", "/api/projects/copy?projectId=p"),
        ("POST", "/api/projects/p/reboot"),
    ]:
        assert (await anon.request(method, api(path))).status_code == 401, (method, path)


# ---------------------------------------------------------------------------------------- save
async def test_save_sets_metadata_and_stores_the_design(admin: Ctx):
    design = {"version": "v1", "elements": {"a": {"type": "wg"}}, "settings": {"unit": "um"}}
    project_id = await admin.create_project(name="Ring", type="WRONoc", design=design)

    project = await admin.get_project(project_id)
    assert project["name"] == "Ring" and project["type"] == "WRONoc"
    assert project["designJsonData"] == {**design, "libraries": None}
    assert datetime.fromisoformat(project["updatedAt"]) > datetime.fromisoformat(project["createdAt"])


async def test_save_only_overwrites_the_parts_that_are_present(admin: Ctx):
    project_id = await admin.create_project(
        design={"version": "v1", "elements": {"a": 1}, "settings": {"s": 1}, "libraries": {"l": 1}}
    )

    # only libraries given: everything else stays
    await admin.client.post(
        api("/api/projects/save-project"),
        json={"projectId": project_id, "name": "N", "type": "T", "designJsonData": {"libraries": {"l": 2}}},
    )
    assert (await admin.get_project(project_id))["designJsonData"] == {
        "version": "v1", "elements": {"a": 1}, "settings": {"s": 1}, "libraries": {"l": 2},
    }

    # no design at all: untouched; name/type are always replaced (null clears them, as in Spring)
    await admin.client.post(api("/api/projects/save-project"), json={"projectId": project_id, "name": "Only name"})
    project = await admin.get_project(project_id)
    assert project["name"] == "Only name" and project["type"] is None
    assert project["designJsonData"]["elements"] == {"a": 1}

    # elements are replaced wholesale, not merged
    await admin.client.post(
        api("/api/projects/save-project"),
        json={"projectId": project_id, "name": "N", "designJsonData": {"elements": {"b": 2}}},
    )
    assert (await admin.get_project(project_id))["designJsonData"]["elements"] == {"b": 2}


async def test_save_accepts_the_design_as_a_json_string_too(admin: Ctx):
    project_id = await admin.create_project(name=None, type=None)
    design = {"version": "v2", "elements": {"x": {"k": [1, 2, 3]}}}
    response = await admin.client.post(
        api("/api/projects/save-project"),
        json={"projectId": project_id, "name": "S", "type": "T", "designJsonData": json.dumps(design)},
    )
    assert response.status_code == 200 and response.json() == {"message": "Save successful"}
    assert (await admin.get_project(project_id))["designJsonData"]["elements"] == design["elements"]

    broken = await admin.client.post(
        api("/api/projects/save-project"),
        json={"projectId": project_id, "name": "S", "designJsonData": "{not json"},
    )
    assert broken.status_code == 400


async def test_unknown_fields_in_the_design_are_dropped(admin: Ctx):
    project_id = await admin.create_project(
        design={"version": "v1", "somethingElse": {"a": 1}, "elements": {"e": 1}}
    )
    assert set((await admin.get_project(project_id))["designJsonData"]) == set(EMPTY_DESIGN)


async def test_save_unknown_project_is_404(admin: Ctx):
    response = await admin.client.post(api("/api/projects/save-project"), json={"projectId": "ghost", "name": "x"})
    assert response.status_code == 404 and response.json()["message"] == "Project not found"


async def test_busy_project_cannot_be_saved(admin: Ctx):
    project_id = await admin.create_project()
    await admin.open_job(project_id)
    assert (await admin.get_project(project_id))["status"] == "BUSY"

    response = await admin.client.post(
        api("/api/projects/save-project"), json={"projectId": project_id, "name": "changed"}
    )
    assert response.status_code == 409
    assert response.json()["message"] == "Project can not be edited and saved when busy."
    assert (await admin.get_project(project_id))["name"] == "Project"


# ---------------------------------------------------------------------------------------- delta save
async def _delta(admin: Ctx, project_id: str, delta: dict | None):
    body: dict = {"projectId": project_id}
    if delta is not None:
        body["elementsRootData"] = delta
    return await admin.client.post(api("/api/projects/delta-save-project"), json=body)


async def test_delta_save_deletes_adds_and_updates_elements(admin: Ctx):
    project_id = await admin.create_project(
        design={"version": "v1", "elements": {"a": {"v": 1}, "b": {"v": 2}, "c": {"v": 3}}, "settings": {"s": 1}}
    )
    response = await _delta(
        admin,
        project_id,
        {
            "deleteIds": ["a", "does-not-exist"],
            "add": [{"d": {"v": 4}}, {"e": {"v": 5}}],
            "update": [{"b": {"v": 20}}],
        },
    )
    assert response.status_code == 200 and response.json() == {"message": "Save successful"}

    design = (await admin.get_project(project_id))["designJsonData"]
    assert design["elements"] == {"b": {"v": 20}, "c": {"v": 3}, "d": {"v": 4}, "e": {"v": 5}}
    assert design["settings"] == {"s": 1} and design["version"] == "v1"  # the rest is untouched


async def test_delta_save_applies_delete_before_add(admin: Ctx):
    project_id = await admin.create_project(design={"elements": {"x": {"v": "old"}}})
    await _delta(admin, project_id, {"deleteIds": ["x"], "add": [{"x": {"v": "new"}}]})
    assert (await admin.get_project(project_id))["designJsonData"]["elements"] == {"x": {"v": "new"}}


async def test_delta_save_on_a_project_without_elements_and_with_empty_delta(admin: Ctx):
    project_id = await admin.create_project(name=None, type=None)  # elements are null here
    assert (await _delta(admin, project_id, {"add": [{"n": {"v": 1}}]})).status_code == 200  # Spring: NullPointerException
    assert (await admin.get_project(project_id))["designJsonData"]["elements"] == {"n": {"v": 1}}

    before = (await admin.get_project(project_id))["updatedAt"]
    assert (await _delta(admin, project_id, None)).status_code == 200
    after = await admin.get_project(project_id)
    assert after["designJsonData"]["elements"] == {"n": {"v": 1}}
    assert after["updatedAt"] > before


async def test_delta_save_does_not_check_busy_like_the_original(admin: Ctx):
    project_id = await admin.create_project(design={"elements": {}})
    await admin.open_job(project_id)
    assert (await _delta(admin, project_id, {"add": [{"a": {"v": 1}}]})).status_code == 200


async def test_delta_save_unknown_project_is_404(admin: Ctx):
    assert (await _delta(admin, "ghost", {"add": []})).status_code == 404


# ---------------------------------------------------------------------------------------- rename
async def _rename(admin: Ctx, project_id: str, new_name: str | None):
    params = {} if new_name is None else {"newName": new_name}
    return await admin.client.put(api(f"/api/projects/{project_id}/rename"), params=params)


async def test_rename(admin: Ctx):
    project_id = await admin.create_project(name="Old")
    response = await _rename(admin, project_id, "New")
    assert response.status_code == 200 and response.json() == {"message": "Rename successful"}
    project = await admin.get_project(project_id)
    assert project["name"] == "New"
    assert project["updatedAt"] > project["createdAt"]


async def test_rename_validation(admin: Ctx):
    project_id = await admin.create_project(name="Same")

    same = await _rename(admin, project_id, "Same")
    assert same.status_code == 400 and same.json()["message"] == "New name must be different from the current name."
    for blank in (None, "", "   "):
        response = await _rename(admin, project_id, blank)
        assert response.status_code == 400 and response.json()["message"] == "New name must not be empty."
    too_long = await _rename(admin, project_id, "x" * 101)
    assert too_long.status_code == 400 and too_long.json()["message"] == "New name must not exceed 100 characters."

    assert (await _rename(admin, project_id, "y" * 100)).status_code == 200  # the limit itself is fine
    assert (await _rename(admin, "ghost", "Whatever")).status_code == 404


async def test_rename_a_project_that_never_had_a_name(admin: Ctx):
    project_id = await admin.create_project(name=None, type=None)
    assert (await _rename(admin, project_id, "First name")).status_code == 200  # Spring: NullPointerException


async def test_busy_project_cannot_be_renamed(admin: Ctx):
    project_id = await admin.create_project()
    await admin.open_job(project_id)
    response = await _rename(admin, project_id, "Other")
    assert response.status_code == 409 and response.json()["message"] == "Project can not be renamed when busy."


# ---------------------------------------------------------------------------------------- copy
async def test_copy_project(admin: Ctx):
    design = {"version": "v1", "elements": {"a": {"deep": {"x": 1}}}, "settings": {"s": 1}}
    original_id = await admin.create_project(name="Ring", type="WRONoc", design=design)
    await admin.open_job(original_id)  # the original is BUSY; the copy must start IDLE

    response = await admin.client.post(api("/api/projects/copy"), params={"projectId": original_id})
    assert response.status_code == 200
    copy = response.json()
    # the Spring app returned the raw entity: note the (unloaded) "jobs" field
    assert set(copy) == {"id", "userId", "name", "type", "status", "createdAt", "updatedAt", "jobs", "designJsonData"}
    assert copy["jobs"] is None
    assert copy["id"] != original_id
    assert copy["name"] == "Ring - Copy" and copy["type"] == "WRONoc" and copy["userId"] == ROOT_ID
    assert copy["status"] == "IDLE"
    assert copy["designJsonData"] == {**design, "libraries": None}
    assert copy["createdAt"] == copy["updatedAt"]

    # the copy is independent of the original
    await admin.client.post(
        api("/api/projects/delta-save-project"),
        json={"projectId": original_id, "elementsRootData": {"deleteIds": ["a"]}},
    )
    assert (await admin.get_project(copy["id"]))["designJsonData"]["elements"] == design["elements"]


async def test_copy_of_an_unnamed_project_and_of_a_missing_one(admin: Ctx):
    unnamed = await admin.create_project(name=None, type=None)
    copy = (await admin.client.post(api("/api/projects/copy"), params={"projectId": unnamed})).json()
    assert copy["name"] == "Copy"  # Spring produced the string "null - Copy"

    ghost = await admin.client.post(api("/api/projects/copy"), params={"projectId": "ghost"})
    assert ghost.status_code == 404


# ---------------------------------------------------------------------------------------- delete / reboot
async def test_delete_project(admin: Ctx):
    project_id = await admin.create_project()
    response = await admin.client.delete(api("/api/projects/delete"), params={"projectId": project_id})
    assert response.status_code == 200 and response.json() == {"message": "Delete successful"}
    assert (await admin.client.get(api(f"/api/projects/{project_id}"))).status_code == 404
    assert (await admin.client.delete(api("/api/projects/delete"), params={"projectId": project_id})).status_code == 404


async def test_delete_is_blocked_while_busy_and_while_jobs_reference_the_project(admin: Ctx):
    project_id = await admin.create_project()
    job_id = await admin.open_job(project_id)

    busy = await admin.client.delete(api("/api/projects/delete"), params={"projectId": project_id})
    assert busy.status_code == 409 and busy.json()["message"] == "Project can not be deleted when busy."

    await admin.finish_job(job_id)
    referenced = await admin.client.delete(api("/api/projects/delete"), params={"projectId": project_id})
    assert referenced.status_code == 409
    assert referenced.json()["message"] == (
        "Cannot delete project as it is referenced by other jobs, please delete job first."
    )

    assert (await admin.client.delete(api("/api/jobs/delete"), params={"jobId": job_id})).status_code == 200
    assert (await admin.client.delete(api("/api/projects/delete"), params={"projectId": project_id})).status_code == 200


async def test_reboot_resets_a_busy_project(admin: Ctx):
    project_id = await admin.create_project()
    await admin.open_job(project_id)
    assert (await admin.get_project(project_id))["status"] == "BUSY"

    response = await admin.client.post(api(f"/api/projects/{project_id}/reboot"))
    assert response.status_code == 200 and response.json() == {"message": "Reboot project successful"}
    assert (await admin.get_project(project_id))["status"] == "IDLE"
    assert (await admin.client.post(api("/api/projects/ghost/reboot"))).status_code == 404


# ---------------------------------------------------------------------------------------- listing
async def _list(admin: Ctx, user_id: str = ROOT_ID, **params):
    response = await admin.client.get(api(f"/api/projects/user/{user_id}"), params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def test_list_only_returns_the_users_projects_in_summary_shape(admin: Ctx):
    mine = await admin.create_project(name="mine")
    other_user = await admin.create_user("other@x.com")
    await admin.create_project(name="theirs", user_id=other_user)

    items = await _list(admin)
    assert [p["id"] for p in items] == [mine]
    assert set(items[0]) == {"id", "userId", "name", "type", "status", "createdAt", "updatedAt"}  # no design
    assert [p["name"] for p in await _list(admin, user_id=other_user)] == ["theirs"]
    assert await _list(admin, user_id="nobody") == []


async def test_list_filters(admin: Ctx):
    await admin.create_project(name="Alpha", type="WRONoc")
    await admin.create_project(name="delta 100%", type="Chiplets")
    await admin.create_project(name="EPS_x", type="chiplets")
    busy_id = await admin.create_project(name="Busy one", type="WRONoc")
    await admin.open_job(busy_id)

    names = lambda items: sorted(p["name"] for p in items)  # noqa: E731
    assert names(await _list(admin, search="ALP")) == ["Alpha"]  # case-insensitive substring
    assert names(await _list(admin, search="100%")) == ["delta 100%"]  # % is literal, not a wildcard
    assert names(await _list(admin, search="_x")) == ["EPS_x"]  # nor is _
    assert names(await _list(admin, type="wronoc")) == ["Alpha", "Busy one"]
    assert names(await _list(admin, type="CHIPLETS")) == ["EPS_x", "delta 100%"]
    assert names(await _list(admin, status="BUSY")) == ["Busy one"]
    assert len(await _list(admin, status="idle")) == 3
    assert len(await _list(admin, status="", type="", search="")) == 4  # blank filters are ignored

    bad_status = await admin.client.get(api(f"/api/projects/user/{ROOT_ID}"), params={"status": "WEIRD"})
    assert bad_status.status_code == 400


async def test_list_sorting_and_paging(admin: Ctx):
    ids = [await admin.create_project(name=name) for name in ("p1", "p2", "p3", "p4", "p5")]

    by_created_desc = await _list(admin, sortBy="createdAt", sortDirection="DESC")
    assert [p["id"] for p in by_created_desc] == list(reversed(ids))

    page2 = await _list(admin, sortBy="name", sortDirection="ASC", page=2, size=2)
    assert [p["name"] for p in page2] == ["p3", "p4"]
    assert [p["name"] for p in await _list(admin, sortBy="name", sortDirection="asc", page=3, size=2)] == ["p5"]
    assert await _list(admin, sortBy="name", sortDirection="ASC", page=4, size=2) == []

    # page / size are coerced, not rejected
    assert len(await _list(admin, page=0, size=0)) == 5
    assert len(await _list(admin, size=-3)) == 5

    # touching a project moves it to the front when sorting by updatedAt (what the dashboard does)
    await admin.client.put(api(f"/api/projects/{ids[0]}/rename"), params={"newName": "touched"})
    recent = await _list(admin, sortBy="updatedAt", sortDirection="DESC", size=1)
    assert recent[0]["id"] == ids[0]

    # snake_case spelling of the sort key works too; unknown keys are a 400
    assert len(await _list(admin, sortBy="created_at", sortDirection="ASC")) == 5
    bad = await admin.client.get(api(f"/api/projects/user/{ROOT_ID}"), params={"sortBy": "bogus", "sortDirection": "ASC"})
    assert bad.status_code == 400 and "Invalid sortBy" in bad.json()["message"]

    # sorting needs both parameters (as in Spring): one alone is ignored, the page is still stable
    assert [p["id"] for p in await _list(admin, sortBy="name")] == sorted(ids)


async def test_list_time_filters_are_strict(admin: Ctx):
    ids = [await admin.create_project(name=f"t{i}") for i in range(5)]
    created = {p["id"]: p["createdAt"] for p in await _list(admin)}

    after = await _list(admin, createdAfter=created[ids[1]], sortBy="createdAt", sortDirection="ASC")
    assert [p["id"] for p in after] == ids[2:]  # strictly later than project #2
    before = await _list(admin, createdBefore=created[ids[3]], sortBy="createdAt", sortDirection="ASC")
    assert [p["id"] for p in before] == ids[:3]
    window = await _list(
        admin, createdAfter=created[ids[0]], createdBefore=created[ids[4]], sortBy="createdAt", sortDirection="ASC"
    )
    assert [p["id"] for p in window] == ids[1:4]

    assert await _list(admin, updatedAfter="2999-01-01T00:00:00") == []
    assert len(await _list(admin, updatedBefore="2999-01-01T00:00:00")) == 5
    assert (await admin.client.get(api(f"/api/projects/user/{ROOT_ID}"), params={"createdAfter": "yesterday"})).status_code == 400


@pytest.mark.parametrize("sort_key", ["id", "name", "type", "status", "createdAt", "updatedAt", "userId"])
async def test_every_documented_sort_key_works(admin: Ctx, sort_key: str):
    await admin.create_project(name="a")
    assert len(await _list(admin, sortBy=sort_key, sortDirection="DESC")) == 1
