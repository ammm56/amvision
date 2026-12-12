"""可选 Windows 浏览器验收，隔离服务与 Runtime 仅在测试内存活。"""

import os
from pathlib import Path
import socket
import subprocess
from threading import Thread

import pytest
import uvicorn

from backend.service.application.auth.default_local_auth_seeder import (
    DEFAULT_LOCAL_AUTH_PASSWORD,
    DEFAULT_LOCAL_AUTH_USERNAME,
)
from tests.api_test_support import build_test_headers
from tests.integration.metrology3d.published_support import published_system
from tests.integration.metrology3d.test_bga_raster import (
    delivered_documents,
    workstation_policy,
)


@pytest.mark.skipif(
    os.name != "nt" or not os.environ.get("AMVISION_BGA_BROWSER"),
    reason="需要 Windows 浏览器及实际 TIFF",
)
def test_runtime_page_with_original_file(tmp_path):
    with published_system(tmp_path, point_cloud_policy=workstation_policy()) as system:
        system.client.post(
            "/api/v1/projects/bootstrap",
            headers=build_test_headers(scopes="*"),
            json={"project_id": "project-1", "display_name": "BGA isolated"},
        ).raise_for_status()
        full = os.environ.get("AMVISION_BGA_FULL") == "1"
        graph, app = delivered_documents(full)
        system.call(
            "PUT",
            f"/projects/project-1/applications/{app.application_id}",
            status=201,
            json={
                "template": graph.model_dump(mode="json"),
                "application": app.model_dump(mode="json"),
            },
        )
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            addr, port = sock.getsockname()
            server = uvicorn.Server(
                uvicorn.Config(system.client.app, lifespan="off", log_level="warning")
            )
            thread = Thread(target=server.run, kwargs={"sockets": [sock]})
            thread.start()
            try:
                env = dict(
                    os.environ,
                    AMVISION_BGA_TEST_USER=DEFAULT_LOCAL_AUTH_USERNAME,
                    AMVISION_BGA_TEST_PASSWORD=DEFAULT_LOCAL_AUTH_PASSWORD,
                )

                def browser(task):
                    return subprocess.run(
                        [
                            "node",
                            "e2e/bga-acceptance.mjs",
                            f"http://{addr}:{port}",
                            task,
                            os.environ["AMVISION_BGA_TIFF"],
                        ],
                        cwd=Path(__file__).resolve().parents[3] / "frontend/web-ui",
                        env=env,
                        check=True,
                        timeout=750,
                        stdout=subprocess.PIPE,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                    ).stdout

                published = browser("publish:" + app.application_id)
                version = next(
                    line.removeprefix("PUBLISHED=")
                    for line in published.splitlines()
                    if line.startswith("PUBLISHED=")
                )
                if os.environ.get("AMVISION_BGA_DRAFT_PREVIEW") == "1":
                    assert version
                    return
                system.start(version, request_timeout_seconds=600 if full else 180)
                print(browser(system.runtime_id), flush=True)
            finally:
                server.should_exit = True
                thread.join(20)
                assert not thread.is_alive()
