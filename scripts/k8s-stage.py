#!/usr/bin/env python3
"""Select stages from kubectl kustomize's canonical YAML output."""
import re
import sys


def resources(content):
    for document in re.split(r"(?m)^---\s*$", content):
        kind = re.search(r"(?m)^kind: (\S+)$", document)
        metadata = re.search(r"(?ms)^metadata:\n(.*?)(?=^\S|\Z)", document)
        if not kind or not metadata:
            continue
        name = re.search(r"(?m)^  name: (\S+)$", metadata[1])
        namespace = re.search(r"(?m)^  namespace: (\S+)$", metadata[1])
        if name:
            yield kind[1], name[1], namespace[1] if namespace else "", document.strip()


def stage_for(kind, name, namespace):
    if kind == "Namespace":
        return 0
    if name in ("vault", "vault-config", "vault-secret", "internal-ingress"):
        return 2
    if namespace == "taz-infra":
        return 1
    if name.startswith("fe-") or name in ("frontend-config", "frontend-ingress"):
        return 3
    return 2


MANIFEST_DOMAIN = "taztech.tr"


def rebase_domain(content, domain):
    """Point the committed manifests/configs at the installation's TAZ_BASE_DOMAIN."""
    if not domain or domain == MANIFEST_DOMAIN:
        return content
    pattern = r"(?<![A-Za-z0-9-])" + re.escape(MANIFEST_DOMAIN) + r"(?![A-Za-z0-9-])"
    return re.sub(pattern, domain, content)


MANIFEST_ROOT = "/opt/taz-saas"


def localize(content, domain, setup_root):
    """Rebase the committed domain and the hostPath root (models/, .data/) to this installation."""
    content = rebase_domain(content, domain)
    if setup_root and setup_root != MANIFEST_ROOT:
        content = re.sub(re.escape(MANIFEST_ROOT) + r"(?=/)", setup_root.rstrip("/"), content)
    return content


def env_value(path, key):
    with open(path) as handle:
        for line in handle:
            if line.startswith(key + "="):
                return line.split("=", 1)[1].strip()
    return ""


def select(content, stage, mode):
    for kind, name, namespace, document in resources(content):
        if stage_for(kind, name, namespace) != stage:
            continue
        if mode == "workloads":
            if kind in ("Deployment", "StatefulSet", "DaemonSet"):
                print(f"{namespace} {kind.lower()}/{name}")
        elif mode == "delete":
            if kind not in ("Namespace", "PersistentVolumeClaim", "Secret", "ConfigMap"):
                print("---\n" + document)
        elif mode == "vault":
            if name in ("vault", "vault-config", "vault-secret"):
                print("---\n" + document)
        else:
            print("---\n" + document)


if __name__ == "__main__":
    if sys.argv[1] == "localize":
        sys.stdout.write(localize(sys.stdin.read(), env_value(sys.argv[2], "TAZ_BASE_DOMAIN"), sys.argv[3]))
    else:
        select(sys.stdin.read(), int(sys.argv[1]), sys.argv[2])
