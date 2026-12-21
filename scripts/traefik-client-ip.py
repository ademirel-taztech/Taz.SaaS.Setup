#!/usr/bin/env python3
"""Decide (and report) whether setup.sh may set `externalTrafficPolicy: Local` on the shared kube-system/traefik Service.

The Gateway reads the visitor address from the X-Forwarded-For header Traefik writes. When the Traefik Service is a LoadBalancer or
NodePort with policy Cluster, kube-proxy/ServiceLB source-NATs the connection and Traefik sees a node address: the visitor IP collapses to one
rate-limit bucket (fail safe for header spoofing, but rate limiting and the audit IP degrade). Policy Local preserves the address, BUT it drops
traffic on every node that has no Traefik pod, and on k3s the Service is owned by a HelmChart, so a patch is reverted by a reconcile. The Service is
shared cluster state, so setup.sh never changes it on its own:

  TAZ_SET_TRAEFIK_EXTERNAL_TRAFFIC_POLICY   (environment wins over K8S/overlays/<env>/.env.setup)
     unset / 0   never patch (default); only report the current policy and what to do
     auto        patch only when the cluster has exactly one node (then no node can lack a Traefik pod)
     1           patch whenever the policy is not Local (multi-node: you vouch that every node runs a Traefik pod)
  anything else  error (exit 1): an unknown value is never read as "on" or silently as "off"

Exit code: 0 = nothing to patch, 10 = the caller should run the patch (only when the human opted in), 1 = error.
Input: `kubectl get service traefik -n kube-system -o json` and `kubectl get nodes -o json` documents (JSON only). Prints the report.
"""
import argparse
import json
import os
import sys
from pathlib import Path

OPT_KEY = "TAZ_SET_TRAEFIK_EXTERNAL_TRAFFIC_POLICY"
MANIFEST = "K8S/config/traefik-helmchartconfig.k3s.yaml"
PATCH = 10


def read_env(path):
    values = {}
    if path and Path(path).is_file():
        for line in Path(path).read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
    return values


def load(path):
    try:
        return json.loads(Path(path).read_text()) if path else {}
    except (OSError, ValueError):
        return {}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--service", required=True)
    ap.add_argument("--nodes", required=True)
    ap.add_argument("--engine", default="k3s")
    ap.add_argument("--setup-file")
    args = ap.parse_args(argv)

    raw = os.environ.get(OPT_KEY)
    if raw is None:
        raw = read_env(args.setup_file).get(OPT_KEY, "")
    mode = raw.strip().lower()
    if mode in ("", "0", "false", "no", "off"):
        mode = "off"
    elif mode in ("1", "true"):
        mode = "on"
    elif mode != "auto":
        print(f"HATA: {OPT_KEY}='{raw}' is not one of 0, 1, auto.", file=sys.stderr)
        return 1

    service = load(args.service)
    spec = service.get("spec") or {}
    kind = spec.get("type", "")
    nodes = len((load(args.nodes).get("items") or []))
    print("Traefik Service (kube-system/traefik) client-IP policy:")
    if not kind:
        print("  UYARI: kube-system/traefik Service not found; verify by hand that the visitor IP reaches the Gateway.")
        print("  would be applied: no")
        return 0
    policy = spec.get("externalTrafficPolicy") or "Cluster"
    if kind not in ("LoadBalancer", "NodePort"):
        print(f"  type: {kind}; the visitor address is preserved without externalTrafficPolicy (hostPort/ClusterIP install): nothing to do.")
        print("  would be applied: no")
        return 0
    print(f"  type: {kind}, nodes: {nodes}, externalTrafficPolicy: {policy}, {OPT_KEY}: {mode}")
    if policy == "Local":
        print("  visitor IP is preserved (policy is already Local).")
        print("  would be applied: no")
        return 0

    apply = mode == "on" or (mode == "auto" and nodes == 1)
    print(f"  would be applied: {'yes' if apply else 'no'}")
    if apply:
        if nodes != 1:
            print(f"  UYARI: {nodes} nodes: Local drops traffic on every node without a Traefik pod. Run Traefik on every node "
                  "(DaemonSet) or set the option back to 0.")
        if args.engine == "k3s":
            print(f"  UYARI: k3s owns this Service through a HelmChart; a reconcile can revert the patch. Make it permanent: copy {MANIFEST} "
                  "to /var/lib/rancher/k3s/server/manifests/traefik-config.yaml on the server (HelmChartConfig).")
        return PATCH
    print("  UYARI: the policy is not Local, so Traefik may see a node/proxy address instead of the visitor: every visitor would share one "
          "rate-limit bucket and the audit IP is the proxy address (fail safe: forged X-Forwarded-For is still not believed).")
    if mode == "auto":
        print(f"  {nodes} nodes: 'auto' only patches single-node clusters.")
    print(f"  To preserve the visitor IP: set {OPT_KEY}=1 (or auto on a single node) in K8S/overlays/<env>/.env.setup and run ./setup.sh again, "
          "after confirming every node that receives traffic runs a Traefik pod.")
    if args.engine == "k3s":
        print(f"  Permanent on k3s (survives a HelmChart reconcile): install the HelmChartConfig {MANIFEST} under "
              "/var/lib/rancher/k3s/server/manifests/ on the server.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
