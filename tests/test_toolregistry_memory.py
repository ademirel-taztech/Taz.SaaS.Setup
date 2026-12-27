"""TAA-137: the ToolRegistry container has room for its file readers at their limits and for the service itself."""
import os
import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
BACKEND = Path(os.environ.get("TAZ_BACKEND_ROOT", ROOT.parent / "Taz.SaaS.Backend"))
HOST = BACKEND / "src/AI/ToolRegistry/Taz.AI.ToolRegistry.Infrastructure/FileReading/FileReaderProcessHost.cs"
# What the service itself was given before it had readers.
SERVICE_MB = 512


def readers_mb() -> int:
    text = HOST.read_text(encoding="utf-8")
    limit = {name: int(mb) for name, mb in re.findall(r"RunLimits (\w+) = new\(.*?(\d+) \* Megabyte,", text)}
    places = {name: int(count) for name, count in re.findall(r"_(\w+)Places = new\((\d+),", text)}
    # Reading and preparing a picture share their places.
    return places["reading"] * max(limit["Reading"], limit["Preparing"]) + places["checking"] * limit["Checking"]


def memory_mb(value: str) -> int:
    number, unit = re.fullmatch(r"(\d+)(Mi|Gi)", value).groups()
    return int(number) * (1024 if unit == "Gi" else 1)


class ToolRegistryMemoryTests(unittest.TestCase):
    def test_both_copies_have_room_for_every_reader_and_the_service(self):
        found = {}
        for path in (ROOT / "K8S/base/backend/toolregistry.yaml", BACKEND / "infra/k8s/base/backend/toolregistry.yaml"):
            deployment = next(d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if d and d["kind"] == "Deployment")
            found[str(path)] = memory_mb(deployment["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]["memory"])
        self.assertEqual(readers_mb(), 1280, "the readers changed: count again")
        for path, limit in found.items():
            self.assertGreaterEqual(limit, readers_mb() + SERVICE_MB, path)
        self.assertEqual(len(set(found.values())), 1, "the two copies differ")

    def test_no_compose_file_gives_it_less(self):
        for path in (*ROOT.glob("docker-compose*.yml"), *BACKEND.glob("docker-compose*.yml")):
            service = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("services", {}).get("toolregistry") or {}
            self.assertNotIn("mem_limit", service, str(path))
            self.assertNotIn("memory", service.get("deploy", {}).get("resources", {}).get("limits", {}), str(path))


if __name__ == "__main__":
    unittest.main()
