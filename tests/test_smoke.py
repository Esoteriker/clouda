from tests.conftest import api, Ctx


async def test_app_boots_and_serves_health(ctx: Ctx):
    response = await ctx.client.get(api("/health"))
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_root_user_can_log_in(ctx: Ctx):
    response = await ctx.login()
    body = response.json()
    assert body["email"] == "root@example.com"
    assert body["role"] == "ADMIN"
    assert body["name"] == "root"
