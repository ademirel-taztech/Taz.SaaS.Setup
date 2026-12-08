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
    if name in ("vault", "vault-config", "vault-secret"):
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


CERT_RESOLVER = "    traefik.ingress.kubernetes.io/router.tls.certresolver: letsencrypt\n"
TLS_SECRET = "taz-tls"
ROUTE_CERT_RESOLVER = "    certResolver: letsencrypt\n"


LOCAL_CA = "taz-local-ca"
LOCAL_CA_PATH = "/etc/taz-ca/ca.crt"


def trust_local_ca(document):
    """Next.js server-side fetches (API_URL) must trust the local CA: mount it, set NODE_EXTRA_CA_CERTS."""
    if re.search(r"(?m)^        (env|volumeMounts):$", document) \
            or re.search(r"(?m)^      volumes:$", document) or document.count("\n      containers:\n      - ") != 1:
        raise SystemExit("trust_local_ca: beklenmeyen frontend Deployment yapısı")
    volume = (f"\n      volumes:\n      - configMap:\n          name: {LOCAL_CA}\n          optional: true\n"
              f"        name: {LOCAL_CA}")
    container = (f"\n      containers:\n      - env:\n        - name: NODE_EXTRA_CA_CERTS\n"
                 f"          value: {LOCAL_CA_PATH}\n        volumeMounts:\n"
                 f"        - mountPath: /etc/taz-ca\n          name: {LOCAL_CA}\n          readOnly: true\n        ")
    return document.replace("\n      containers:\n      - ", volume + container, 1)


def selfsigned_tls(content):
    """Local installs: drop the Let's Encrypt resolver, serve ingress hosts from the taz-tls secret,
    and let frontend pods trust the local CA."""
    out = []
    for document in re.split(r"(?m)^---\s*$", content):
        if re.search(r"(?m)^kind: Ingress$", document) and CERT_RESOLVER in document:
            document = document.replace(CERT_RESOLVER, "").rstrip("\n") + "\n"
            hosts = re.findall(r"(?m)^  - host: (\S+)$", document)
            if hosts and not re.search(r"(?m)^  tls:$", document):
                document += "  tls:\n  - hosts:\n" + "".join(f"    - {h}\n" for h in hosts)
                document += f"    secretName: {TLS_SECRET}\n"
        elif re.search(r"(?m)^kind: IngressRoute$", document):
            document = document.replace(ROUTE_CERT_RESOLVER, f"    secretName: {TLS_SECRET}\n")
        elif re.search(r"(?m)^kind: Deployment$", document) and re.search(r"(?m)^  name: fe-\S+$", document):
            document = trust_local_ca(document)
        out.append(document)
    return "---".join(out)


SINGLE_NODE_STRATEGY = ("  strategy:\n    rollingUpdate:\n      maxSurge: 0\n      maxUnavailable: 1\n"
                        "    type: RollingUpdate\n")


SINGLE_NODE_PROGRESS_DEADLINE = 1800


def single_node(content):
    """One node has no spare CPU for a second copy of every pod during a restart: replace the old
    pod first (maxSurge 0) instead of surging. Deployments with an explicit strategy keep it.
    Every service restarts at once and waits on its dependencies over shared CPU, so the default
    10 min progress deadline is too short (agent failed it while conversation was still starting)."""
    out = []
    for document in re.split(r"(?m)^---\s*$", content):
        if re.search(r"(?m)^kind: Deployment$", document):
            if len(re.findall(r"(?m)^  template:$", document)) != 1 or len(re.findall(r"(?m)^spec:$", document)) != 1:
                raise SystemExit("single_node: beklenmeyen Deployment yapısı")
            if not re.search(r"(?m)^  strategy:$", document):
                document = re.sub(r"(?m)^  template:$", SINGLE_NODE_STRATEGY + "  template:", document, count=1)
            if not re.search(r"(?m)^  progressDeadlineSeconds:", document):
                document = re.sub(r"(?m)^spec:$", f"spec:\n  progressDeadlineSeconds: {SINGLE_NODE_PROGRESS_DEADLINE}",
                                  document, count=1)
        out.append(document)
    return "---".join(out)


APPARMOR_UNCONFINED = "        appArmorProfile:\n          type: Unconfined\n"


def apparmor_unconfined(content):
    """Ubuntu 25.04+ (kernel.apparmor_restrict_unprivileged_unconfined=1) labels container processes
    `cri-containerd.apparmor.d//&unconfined`, which k3s's generated profile does not accept as a
    signal peer: a process cannot even signal itself. A crashing .NET service then cannot deliver
    its own SIGABRT and spins in abort() at its CPU limit instead of exiting. Run the pods without
    that profile on such hosts."""
    out = []
    for document in re.split(r"(?m)^---\s*$", content):
        if re.search(r"(?m)^kind: (Deployment|StatefulSet)$", document):
            pod_spec = re.findall(r"(?m)^  template:\n(?:    .*\n)*?    spec:\n", document)
            if len(pod_spec) != 1:
                raise SystemExit("apparmor_unconfined: beklenmeyen pod şablonu yapısı")
            if "\n        appArmorProfile:\n" not in document:
                if re.search(r"(?m)^      securityContext:$", document):
                    document = re.sub(r"(?m)^      securityContext:\n", "      securityContext:\n" + APPARMOR_UNCONFINED,
                                      document, count=1)
                else:
                    document = document.replace(pod_spec[0], pod_spec[0] + "      securityContext:\n"
                                                + APPARMOR_UNCONFINED, 1)
        out.append(document)
    return "---".join(out)


DNS_BEGIN = "# taz-local-dns begin"
DNS_END = "# taz-local-dns end"


def dns_block(domain, ip):
    """CoreDNS server block: <domain> and every *.<domain> resolve to the ingress node (Traefik 80/443)."""
    return (f"{DNS_BEGIN}\n{domain}:53 {{\n    errors\n"
            f"    template IN A {domain} {{\n"
            f"        answer \"{{{{ .Name }}}} 60 IN A {ip}\"\n        fallthrough\n    }}\n"
            f"    template ANY ANY {domain} {{\n        rcode NOERROR\n    }}\n}}\n{DNS_END}\n")


def corefile_with_dns(corefile, domain, ip):
    corefile = re.sub(rf"(?s)\n?{DNS_BEGIN}.*?{DNS_END}\n?", "\n", corefile).rstrip("\n") + "\n"
    return corefile + dns_block(domain, ip)


def env_value(path, key):
    with open(path) as handle:
        for line in handle:
            if line.startswith(key + "="):
                return line.split("=", 1)[1].strip()
    return ""


STORAGE_ROUTE = ("rustfs-public", "rustfs-public-host", "storage-public")
STORAGE_IP_PLACEHOLDER = "S3_ENDPOINT_IP"


def storage_address(endpoint):
    """(IPv4, port) of the host RustFS behind S3__ENDPOINT, or None when pods cannot reach it by IP."""
    import ipaddress
    import socket
    from urllib.parse import urlparse
    parsed = urlparse(endpoint)
    if not parsed.hostname:
        return None
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        ip = ipaddress.ip_address(socket.gethostbyname(parsed.hostname))
    except (OSError, ValueError):
        return None
    if ip.version != 4 or ip.is_loopback or ip.is_unspecified:
        return None
    return str(ip), port


def storage_endpoint(content, vault_sync_path):
    """Point the dm.<domain> read-only route at the RustFS address from S3__ENDPOINT. When that
    address is unusable (missing, loopback, unresolvable) the route is left out with a warning:
    the rest of the installation does not depend on it."""
    try:
        address = storage_address(env_value(vault_sync_path, "S3__ENDPOINT").strip("\"'"))
    except OSError:
        address = None
    out = []
    for document in re.split(r"(?m)^---\s*$", content):
        name = re.search(r"(?m)^  name: (\S+)$", document)
        if name and name[1] in STORAGE_ROUTE and re.search(r"(?m)^  namespace: taz-prod$", document):
            if address is None:
                continue
            if re.search(r"(?m)^kind: EndpointSlice$", document):
                document = document.replace(STORAGE_IP_PLACEHOLDER, address[0])
                document = re.sub(r"(?m)^(  port: )\d+$", rf"\g<1>{address[1]}", document)
        out.append(document)
    if address is None:
        print("UYARI: S3__ENDPOINT'ten RustFS IP adresi çıkarılamadı; dm.<domain> yönlendirmesi kurulmadı.",
              file=sys.stderr)
    return "---".join(out)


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
    if sys.argv[1] == "dns-patch":
        # dns-patch <custom|corefile> <domain> <ip>: kubectl merge patch JSON for the CoreDNS ConfigMap
        import json
        target, domain, ip = sys.argv[2], sys.argv[3], sys.argv[4]
        if target == "custom":
            data = {"taz-local.server": dns_block(domain, ip)}
        else:
            data = {"Corefile": corefile_with_dns(sys.stdin.read(), domain, ip)}
        print(json.dumps({"data": data}))
    elif sys.argv[1] == "single-node":
        sys.stdout.write(single_node(sys.stdin.read()))
    elif sys.argv[1] == "apparmor-unconfined":
        sys.stdout.write(apparmor_unconfined(sys.stdin.read()))
    elif sys.argv[1] == "selfsigned-tls":
        sys.stdout.write(selfsigned_tls(sys.stdin.read()))
    elif sys.argv[1] == "storage-endpoint":
        sys.stdout.write(storage_endpoint(sys.stdin.read(), sys.argv[2]))
    elif sys.argv[1] == "localize":
        sys.stdout.write(localize(sys.stdin.read(), env_value(sys.argv[2], "TAZ_BASE_DOMAIN"), sys.argv[3]))
    else:
        select(sys.stdin.read(), int(sys.argv[1]), sys.argv[2])
