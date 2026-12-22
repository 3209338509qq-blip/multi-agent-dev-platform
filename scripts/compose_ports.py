"""Check published loopback ports from the host, outside the Docker VM."""
import http.client
import json
import os
import shlex
import subprocess
import time


def check_port(service, internal, variable):
    compose = shlex.split(os.getenv("COMPOSE", "docker compose"))
    address = subprocess.check_output([*compose, "port", service, str(internal)], text=True).strip()
    host, _, port = address.rpartition(":")
    if host != "127.0.0.1" or not port.isdecimal():
        raise SystemExit(f"请检查 {service} 的本机回环地址映射")

    deadline = time.monotonic() + 12
    while True:
        connection = http.client.HTTPConnection(host, int(port), timeout=2)
        try:
            connection.request("GET", "/health")
            response = connection.getresponse()
            body = json.loads(response.read(4096))
            if (response.status == 200 and isinstance(body, dict)
                    and body.get("service") == "multi-agent-dev-platform" and body.get("status") == "ok"):
                print(f"{service}  http://{address}/")
                return
            break
        except (OSError, http.client.HTTPException, ValueError):
            if time.monotonic() >= deadline:
                break
            time.sleep(0.5)
        finally:
            connection.close()
    raise SystemExit(f"无法通过 {address} 连接工作台。请检查端口占用或修改 {variable} 后重新启动。")


if __name__ == "__main__":
    check_port("frontend", 80, "MADP_WEB_PORT")
    check_port("backend", 8000, "MADP_BACKEND_PORT")
