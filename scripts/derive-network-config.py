#!/usr/bin/env python3
"""Derive the trusted-network CIDRs of the pentest-carryover (BL-006/BL-008) from the live cluster.

Gateway:TrustedProxyNetworks   CIDR(s) whose peers may set X-Forwarded-For (Traefik and the frontend BFF pods).
Content:TrustedGatewayNetworks CIDR(s) whose peers (the Gateway pod) may set X-Taz-Client-Ip.

Both are the POD network(s) of the cluster nodes (node.spec.podCIDRs, e.g. one /24 of 10.42.0.0/16 on a single k3s node). Node
addresses, the Service CIDR, Docker bridges, the host network and any address outside the pod network are NEVER included: an
address that an external client can originate from would make a spoofed X-Forwarded-For believed.

The result is written to `.env.network` (script-owned, rewritten on every run, 0600, gitignored); scripts/prepare-k8s-env.py applies it
with the highest precedence. A value a human pinned (K8S/overlays/<env>/.env.setup non-blank, or TAZ_TRUSTED_PROXY_CIDRS /
TAZ_TRUSTED_GATEWAY_CIDRS in the environment, comma separated) is validated and used instead of detection.

Refuses (exit 1, message names the fix) when the networks cannot be derived or are unsafe:
  * no node reports a pod CIDR and the pod network cannot be proven from observed pod addresses,
  * a derived or pinned network is not a CIDR or is wider than IPv4 /8 or IPv6 /32 (the services refuse it),
  * the observed Traefik pod address is not inside the Gateway trust list (every visitor would share one rate-limit bucket),
  * Traefik trusts client-supplied forwarded headers (forwardedHeaders.insecure or trustedIPs 0.0.0.0/0, ::/0).

Usage:
  derive-network-config.py --env prod|dev --nodes nodes.json [--kube-system-pods pods.json] [--traefik traefik-deployment.json]
                           [--setup-file K8S/overlays/prod/.env.setup] --output .env.network [--check-only]
The JSON files are `kubectl get ... -o json` output (setup.sh passes them; tests pass fixtures). Prints CIDRs, never secrets.
"""
import argparse
import ipaddress
import json
import os
import re
import sys
import tempfile
from pathlib import Path

PROXY_KEY = "Gateway__TrustedProxyNetworks"
GATEWAY_KEY = "Content__TrustedGatewayNetworks"
K3S_DEFAULT_POD_CIDR = "10.42.0.0/16"


class DeriveError(Exception):
    pass


def validate_cidr(value, label):
    try:
        net = ipaddress.ip_network(value.strip(), strict=False)
    except ValueError:
        raise DeriveError(f"{label}: '{value}' is not a CIDR")
    if (net.version == 4 and net.prefixlen < 8) or (net.version == 6 and net.prefixlen < 32):
        raise DeriveError(f"{label}: {net} is wider than IPv4 /8 or IPv6 /32 (the service refuses to start with it)")
    if net.is_loopback or net.is_unspecified or net.is_multicast:
        raise DeriveError(f"{label}: {net} is not a pod network")
    return str(net)


def read_env(path):
    values = {}
    if path and Path(path).is_file():
        for line in Path(path).read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
    return values


def pinned_from_file(values, prefix):
    """Indexed keys <prefix>__0..n that a human set (non-blank) in .env.setup."""
    found = []
    for key, value in values.items():
        match = re.fullmatch(re.escape(prefix) + r"__(\d+)", key, re.I)
        if match and value:
            found.append((int(match[1]), value))
    return [value for _, value in sorted(found)]


def node_pod_cidrs(nodes):
    cidrs = []
    for node in nodes.get("items", []):
        spec = node.get("spec", {})
        for cidr in spec.get("podCIDRs") or ([spec["podCIDR"]] if spec.get("podCIDR") else []):
            if cidr not in cidrs:
                cidrs.append(cidr)
    return cidrs


def pod_ips(pods, selector):
    ips = []
    for pod in (pods or {}).get("items", []):
        labels = pod.get("metadata", {}).get("labels", {})
        if all(labels.get(k) == v for k, v in selector.items()) and not pod.get("spec", {}).get("hostNetwork"):
            ip = pod.get("status", {}).get("podIP")
            if ip:
                ips.append(ip)
    return ips


def inside(ip, cidrs):
    address = ipaddress.ip_address(ip)
    return any(address in ipaddress.ip_network(c) for c in cidrs)


def traefik_problems(deployment):
    """Traefik must overwrite, not trust, a client-supplied X-Forwarded-For."""
    problems = []
    for item in (deployment or {}).get("items", []):
        for container in item.get("spec", {}).get("template", {}).get("spec", {}).get("containers", []):
            for arg in container.get("args") or []:
                if re.search(r"forwardedHeaders\.insecure(=true)?$", arg):
                    problems.append(f"Traefik argument '{arg}' trusts client-supplied X-Forwarded-* headers")
                match = re.search(r"forwardedHeaders\.trustedIPs=(.*)$", arg)
                if match:
                    for entry in match[1].split(","):
                        entry = entry.strip()
                        try:
                            net = ipaddress.ip_network(entry, strict=False)
                        except ValueError:
                            continue
                        if net.prefixlen == 0 or (net.version == 4 and net.prefixlen < 8):
                            problems.append(f"Traefik forwardedHeaders.trustedIPs contains {net}: any client could set X-Forwarded-For")
    return problems


def derive(env, nodes, kube_system_pods, traefik, setup_values, environ):
    notes = []
    pinned_proxy = [c for c in (environ.get("TAZ_TRUSTED_PROXY_CIDRS", "").split(",")) if c.strip()] \
        or pinned_from_file(setup_values, PROXY_KEY)
    pinned_gateway = [c for c in (environ.get("TAZ_TRUSTED_GATEWAY_CIDRS", "").split(",")) if c.strip()] \
        or pinned_from_file(setup_values, GATEWAY_KEY)

    problems = traefik_problems(traefik)
    if problems:
        raise DeriveError("Insecure Traefik forwarded-header trust: " + "; ".join(problems)
                          + ". Remove it (Traefik then overwrites X-Forwarded-For with the real peer) and run ./setup.sh again.")

    detected = []
    if not (pinned_proxy and pinned_gateway):
        detected = node_pod_cidrs(nodes)
        if detected:
            notes.append("pod network from node.spec.podCIDRs: " + ", ".join(detected))
        else:
            observed = pod_ips(kube_system_pods, {"k8s-app": "kube-dns"}) + pod_ips(kube_system_pods, {"app.kubernetes.io/name": "traefik"})
            if observed and inside_all(observed, [K3S_DEFAULT_POD_CIDR]):
                detected = [K3S_DEFAULT_POD_CIDR]
                notes.append(f"nodes report no podCIDRs; every observed kube-system pod address is inside the k3s default {K3S_DEFAULT_POD_CIDR}")
            else:
                raise DeriveError("The pod network could not be derived (nodes report no podCIDRs and the observed pod addresses are not in "
                                  f"the k3s default {K3S_DEFAULT_POD_CIDR}). Set the pod CIDR once: TAZ_TRUSTED_PROXY_CIDRS=<cidr> "
                                  "TAZ_TRUSTED_GATEWAY_CIDRS=<cidr> ./setup.sh, or write "
                                  f"{PROXY_KEY}__0= / {GATEWAY_KEY}__0= into K8S/overlays/{env}/.env.setup.")
    proxy = [validate_cidr(c, PROXY_KEY) for c in (pinned_proxy or detected)]
    gateway = [validate_cidr(c, GATEWAY_KEY) for c in (pinned_gateway or detected)]
    if pinned_proxy:
        notes.append("Gateway trust list pinned by a human (not detected)")
    if pinned_gateway:
        notes.append("Content trust list pinned by a human (not detected)")

    for label, selector in (("Traefik", {"app.kubernetes.io/name": "traefik"}),):
        for ip in pod_ips(kube_system_pods, selector):
            if not inside(ip, proxy):
                raise DeriveError(f"{label} pod address {ip} is not inside the Gateway trust list {', '.join(proxy)}: the Gateway would ignore "
                                  "X-Forwarded-For and every visitor would share one rate-limit bucket. Pin the correct pod CIDR "
                                  "(TAZ_TRUSTED_PROXY_CIDRS) and run ./setup.sh again.")
    return proxy, gateway, notes


def inside_all(ips, cidrs):
    return all(inside(ip, cidrs) for ip in ips)


def render(proxy, gateway):
    lines = ["# Script-owned: rewritten by scripts/derive-network-config.py on every ./setup.sh run. Do not edit; pin values in",
             "# K8S/overlays/<env>/.env.setup (or TAZ_TRUSTED_PROXY_CIDRS / TAZ_TRUSTED_GATEWAY_CIDRS) instead."]
    lines += [f"{PROXY_KEY}__{i}={c}" for i, c in enumerate(proxy)]
    lines += [f"{GATEWAY_KEY}__{i}={c}" for i, c in enumerate(gateway)]
    return "\n".join(lines) + "\n"


def write_if_changed(path, content):
    path = Path(path)
    if path.is_file() and path.read_text() == content:
        os.chmod(path, 0o600)
        return False
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        os.chmod(temp, 0o600)
        handle.write(content)
    os.replace(temp, path)
    return True


def load(path):
    if not path:
        return None
    return json.loads(Path(path).read_text())


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--env", choices=["dev", "prod"], required=True)
    ap.add_argument("--nodes", required=True)
    ap.add_argument("--kube-system-pods")
    ap.add_argument("--traefik")
    ap.add_argument("--setup-file")
    ap.add_argument("--output", required=True)
    ap.add_argument("--check-only", action="store_true", help="print the result, write nothing")
    args = ap.parse_args(argv)
    try:
        proxy, gateway, notes = derive(args.env, load(args.nodes), load(args.kube_system_pods), load(args.traefik),
                                       read_env(args.setup_file), os.environ)
    except DeriveError as error:
        print(f"HATA (trusted networks): {error}", file=sys.stderr)
        return 1
    for note in notes:
        print(f"  {note}")
    print(f"  {PROXY_KEY}: {', '.join(proxy)}")
    print(f"  {GATEWAY_KEY}: {', '.join(gateway)}")
    if args.check_only:
        return 0
    changed = write_if_changed(args.output, render(proxy, gateway))
    print(f"  {args.output}: " + ("yazıldı" if changed else "değişiklik yok"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
