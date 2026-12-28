from conftest import NOW, api

EXPECTED_PATHS = {
    "/healthz",
    "/members",
    "/members/{member_id}",
    "/leases",
    "/leases/{lease_id}",
    "/leases/{lease_id}/cancel",
    "/leases/{lease_id}/preview",
    "/leases/{lease_id}/invoices",
    "/invoices/{invoice_id}",
    "/invoices/{invoice_id}/pay",
}


def test_healthz_reports_v2_backends_and_twelve_routes(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json()["status"] == "ok"
    body = r.json()
    assert body["schema_version"] == "v2"
    assert body["read_backend"] == "postgres" and body["write_backend"] == "dual"

    paths = client.get("/openapi.json").json()["paths"]
    assert set(paths) == EXPECTED_PATHS
    verbs = {"get", "post", "put", "patch", "delete"}
    operations = sum(1 for item in paths.values() for verb in item if verb in verbs)
    assert operations == 12
