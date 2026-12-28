"""Tests for scripts/lint-kubernetes. Run: python3 -m unittest discover -s scripts

Each guard gets a minimal tree that passes and one break per way it can fail. The
trees are built in a temp dir and kubectl is replaced, so no test reads the live tree.
"""
import contextlib
import importlib.machinery
import importlib.util
import io
import os
import subprocess
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
_loader = importlib.machinery.SourceFileLoader("lint_kubernetes", os.path.join(HERE, "lint-kubernetes"))
_spec = importlib.util.spec_from_loader("lint_kubernetes", _loader)
lk = importlib.util.module_from_spec(_spec)
_loader.exec_module(lk)

HOME = "clusters/homelab"
SKYLAB = "clusters/skylab"
RELEASE = 'spec:\n  chart:\n    spec:\n      version: "2.0.0"\n'
NO_NODEPORT = "spec:\n  type: LoadBalancer\n  allocateLoadBalancerNodePorts: false\n"
KUBE_COMPONENTS = 'prometheus.relabel "kube_components" {\n  rule {\n    action = "drop"\n  }\n}\n'

NARROW = "endpointSelector:\n    matchLabels:\n      app: x"

METADATA_DENY = """\
apiVersion: cilium.io/v2
kind: CiliumClusterwideNetworkPolicy
metadata:
  name: deny-metadata
spec:
  egressDeny:
  - toCIDRSet:
    - cidr: 169.254.0.0/16
  enableDefaultDeny:
    egress: false
  endpointSelector: {}
"""


def egress_policy(namespace):
    return f"""\
apiVersion: v1
kind: Service
metadata:
  name: app
  namespace: {namespace}
spec:
  type: ClusterIP
---
apiVersion: cilium.io/v2
kind: CiliumNetworkPolicy
metadata:
  name: default-deny
  namespace: {namespace}
spec:
  egress:
  - toEndpoints:
    - matchLabels:
        k8s-app: kube-dns
  endpointSelector: {{}}
"""


# A tree every guard passes, as {path under the repo root: text}.
GOOD = {
    "versions.env": (
        "# renovate: datasource=x depName=y\nFLUX_VERSION=v1.2.3\n"
        "# renovate: datasource=x depName=y\nCILIUM_VERSION=1.0.0\n"
        "# A schematic is no version.\nTALOS_SCHEMATIC_ID=abc\n"
        "# renovate: datasource=x depName=y\nALLOY_CHART_VERSION=2.0.0\n"),
    "kubernetes/README.md": "# not a manifest\n",
    f"kubernetes/{HOME}/kustomization.yaml": "resources:\n  - cilium/ks.yaml\n",
    f"kubernetes/{HOME}/flux-system/gotk-components.yaml": "---\n# Flux Version: v1.2.3\n",
    f"kubernetes/{HOME}/flux-system/gotk-sync.yaml": f"spec:\n  path: ./kubernetes/{HOME}\n",
    f"kubernetes/{HOME}/cilium/ks.yaml": f"spec:\n  path: ./kubernetes/{HOME}/cilium/app\n",
    f"kubernetes/{HOME}/cilium/app/ocirepository.yaml": 'spec:\n  ref:\n    tag: "1.0.0"\n',
    f"kubernetes/{HOME}/alloy/app/alloy/helmrelease.yaml": RELEASE,
    f"kubernetes/{HOME}/alloy/app/alloy-cluster/helmrelease.yaml": RELEASE,
    f"kubernetes/{HOME}/alloy/app/alloy-events/helmrelease.yaml": RELEASE,
    f"kubernetes/{HOME}/alloy/app/config/config.alloy": f"// node\n{KUBE_COMPONENTS}",
    f"kubernetes/{HOME}/alloy/app/config/cluster.alloy": f"// cluster\n{KUBE_COMPONENTS}\n// more\n",
    f"kubernetes/{HOME}/host-monitoring/app/alloy-gateway/helmrelease.yaml": RELEASE,
    f"kubernetes/{HOME}/host-monitoring/app/alloy-gateway/service-syslog.yaml": NO_NODEPORT,
    f"kubernetes/{HOME}/host-monitoring/app/graphite-exporter.yaml": NO_NODEPORT,
    f"kubernetes/{HOME}/host-monitoring/app/alloy-talos/helmrelease.yaml": RELEASE,
    f"kubernetes/{HOME}/host-monitoring/app/alloy-talos/service-talos-logs.yaml": (
        "spec:\n  loadBalancerSourceRanges: ${TALOS_NODE_SOURCE_RANGES:=[127.0.0.1/32]}\n"
        "  allocateLoadBalancerNodePorts: false\n"),
    f"kubernetes/{HOME}/monitoring/app/ingest/ingressroutes.yaml": (
        "# `ingest` is the entry point\nspec:\n  entryPoints:\n    - ingest\n  routes:\n"
        "    - middlewares:\n        - name: ingest-auth\n---\nspec:\n  entryPoints:\n    - ingest\n"),
    f"kubernetes/{HOME}/restic-server/app/ingressroute.yaml": "spec:\n  entryPoints:\n    - ingest\n",
    f"kubernetes/{HOME}/traefik/app/values.yaml": (
        "ports:\n  web:\n    asDefault: true\n  websecure:\n    asDefault: true\n"
        "  uploads:\n    port: 8443\n  ingest:\n    port: 9443\n"),
    f"kubernetes/{HOME}/monitoring/app/grafana/values.yaml": (
        "image:\n  tag: 1.2.3-distroless\ninitContainers:\n"
        "  - name: plugins\n    image: docker.io/grafana/grafana:1.2.3-distroless\n"),
    f"kubernetes/{HOME}/glance/app/config/glance.yml": (
        "pages:\n  - sites:\n      - title: A\n        icon: /assets/a.svg\n"
        "      - icon: auto-invert /assets/b.svg\n"),
    f"kubernetes/{HOME}/glance/app/icons/a.svg": "<svg/>\n",
    f"kubernetes/{HOME}/glance/app/icons/b.svg": "<svg/>\n",
    f"kubernetes/{HOME}/glance/app/icons/kustomization.yaml": (
        "configMapGenerator:\n  - name: glance-icons\n    files:\n      - a.svg\n      - b.svg\n"),
    f"kubernetes/{HOME}/cluster-secrets/netbox.json": '{"KEY": {"device": "Name"}}\n',
    f"kubernetes/{HOME}/cluster-secrets/app/secrets.sops.yaml": (
        "kind: Secret\nstringData:\n    K: ENC[x]\nsops:\n    mac: ENC[y]\n"),
    f"kubernetes/{SKYLAB}/kustomization.yaml": "resources:\n  - cilium/ks.yaml\n  - cilium-policies/ks.yaml\n",
    f"kubernetes/{SKYLAB}/flux-system/gotk-components.yaml": "---\n# Flux Version: v1.2.3\n",
    f"kubernetes/{SKYLAB}/flux-system/gotk-sync.yaml": f"spec:\n  path: ./kubernetes/{SKYLAB}\n",
    f"kubernetes/{SKYLAB}/cilium/ks.yaml": f"spec:\n  path: ./kubernetes/{SKYLAB}/cilium/app\n",
    f"kubernetes/{SKYLAB}/cilium/app/ocirepository.yaml": 'spec:\n  ref:\n    tag: "1.0.0"\n',
    f"kubernetes/{SKYLAB}/cilium/app/values.yaml": (
        '# comment\nnodePort:\n  addresses: ["127.0.0.0/8"]\n\nsecurityContext:\n  privileged: false\n'),
    f"kubernetes/{SKYLAB}/traefik/app/values.yaml": (
        "ports:\n  websecure:\n    asDefault: true\n    nodePort: 30444\n"
        "  public:\n    port: 8200\n    expose:\n      default: false\n      internal: true\n"
        "    exposedPort: 80\n    http:\n      middlewares:\n        - traefik-crowdsec-bouncer@kubernetescrd\n"
        "providers:\n  kubernetesIngress:\n    enabled: false\n"),
    f"kubernetes/{SKYLAB}/cilium-policies/ks.yaml": f"spec:\n  path: ./kubernetes/{SKYLAB}/cilium-policies/app\n",
    f"kubernetes/{SKYLAB}/cilium-policies/app/kustomization.yaml": "resources: []\n",
    f"kubernetes/{SKYLAB}/joelst/ks.yaml": f"spec:\n  path: ./kubernetes/{SKYLAB}/joelst/app\n",
    f"kubernetes/{SKYLAB}/joelst/app/kustomization.yaml": "resources: []\n",
    f"kubernetes/{SKYLAB}/alloy/ks.yaml": f"spec:\n  path: ./kubernetes/{SKYLAB}/alloy/app\n",
    f"kubernetes/{SKYLAB}/alloy/app/helmrelease.yaml": RELEASE,
}
GOOD_RENDERS = {
    f"{SKYLAB}/cilium-policies/app": METADATA_DENY,
    f"{SKYLAB}/joelst/app": egress_policy("joelst"),
    f"{SKYLAB}/alloy/app": egress_policy("alloy"),
    f"{SKYLAB}/traefik/app": egress_policy("traefik"),
}


class TreeCase(unittest.TestCase):
    """Runs each test inside a fresh copy of GOOD, with kubectl kustomize answered from self.renders."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.realpath(tmp.name)
        for path, text in GOOD.items():
            self.write(os.path.join(self.root, path), text)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(os.path.join(self.root, "kubernetes"))
        self.renders = dict(GOOD_RENDERS)
        patcher = mock.patch.object(lk, "kustomize", self.fake_kustomize)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_kustomize(self, directory):
        if not os.path.isdir(directory):
            raise lk.Failure(f"kustomize: no directory {directory}")
        return self.renders.get(directory, "")

    def write(self, path, text):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def edit(self, path, old, new):
        with open(path) as f:
            text = f.read()
        self.assertIn(old, text)
        self.write(path, text.replace(old, new))

    def failure(self, guard, *args):
        with self.assertRaises(lk.Failure) as caught:
            guard(*args)
        return str(caught.exception)


class SedRange(unittest.TestCase):
    def test_prints_from_each_start_through_the_next_end(self):
        lines = ["a:", " 1", "b:", " 2", "a:", " 3"]
        self.assertEqual(lk.sed_range(lines, lk.re.compile("^a:"), lk.re.compile("^[a-z]:$")),
                         ["a:", " 1", "b:", "a:", " 3"])


class Versions(TreeCase):
    def test_reads_the_three_pins(self):
        versions = lk.read_versions(os.path.join(self.root, "versions.env"))
        self.assertEqual((versions["FLUX_VERSION"], versions["CILIUM_VERSION"], versions["ALLOY_CHART_VERSION"]),
                         ("v1.2.3", "1.0.0", "2.0.0"))

    def test_a_missing_pin_stops_the_run(self):
        path = os.path.join(self.root, "versions.env")
        self.edit(path, "CILIUM_VERSION=1.0.0\n", "")
        with self.assertRaises(SystemExit) as caught:
            lk.read_versions(path)
        self.assertIn("CILIUM_VERSION missing", str(caught.exception))


class FluxComponentsVersion(TreeCase):
    def test_header_at_the_pin_passes(self):
        self.assertEqual(lk.flux_components_version(HOME, "v1.2.3"),
                         f"{HOME}/flux-system/gotk-components.yaml at v1.2.3")

    def test_header_at_another_version_fails(self):
        self.assertIn("is not at v1.2.4; run 'make generate'.", self.failure(lk.flux_components_version, HOME, "v1.2.4"))


class CiliumChartVersion(TreeCase):
    def test_tag_at_the_pin_passes(self):
        self.assertEqual(lk.cilium_chart_version(SKYLAB, "1.0.0"), f"{SKYLAB}/cilium/app/ocirepository.yaml at 1.0.0")

    def test_tag_at_another_version_fails(self):
        self.assertIn("bump versions.env and the tag together", self.failure(lk.cilium_chart_version, SKYLAB, "1.0.1"))

    def test_unquoted_tag_fails(self):
        self.edit(f"{HOME}/cilium/app/ocirepository.yaml", '"1.0.0"', "1.0.0")
        self.assertIn(f"{HOME}/cilium/app/ocirepository.yaml is not at 1.0.0",
                      self.failure(lk.cilium_chart_version, HOME, "1.0.0"))


class VersionsAnnotated(TreeCase):
    def test_every_annotated_version_passes(self):
        self.assertEqual(lk.versions_annotated(), "every versions.env version is annotated for Renovate")

    def test_a_version_under_another_comment_fails_and_is_named(self):
        path = os.path.join(self.root, "versions.env")
        self.edit(path, "# renovate: datasource=x depName=y\nCILIUM_VERSION", "# Cilium CNI chart.\nCILIUM_VERSION")
        self.assertEqual(
            self.failure(lk.versions_annotated),
            '../versions.env: CILIUM_VERSION=1.0.0 has no "# renovate:" comment on the line above, so nothing bumps it.')

    def test_every_bare_version_is_reported(self):
        self.write(os.path.join(self.root, "versions.env"), "FLUX_VERSION=v1\n\nHELM_VERSION=v4\n")
        message = self.failure(lk.versions_annotated)
        self.assertIn("FLUX_VERSION=v1 has no", message)
        self.assertIn("HELM_VERSION=v4 has no", message)


class AlloyChartVersions(TreeCase):
    def test_every_release_at_the_pin_passes(self):
        self.assertEqual(lk.alloy_chart_versions("2.0.0"), "every Alloy HelmRelease at chart 2.0.0")

    def test_one_release_behind_fails_and_is_named(self):
        self.edit(f"{SKYLAB}/alloy/app/helmrelease.yaml", "2.0.0", "1.9.0")
        self.assertIn(f"{SKYLAB}/alloy/app/helmrelease.yaml is not at chart 2.0.0",
                      self.failure(lk.alloy_chart_versions, "2.0.0"))


class TalosLogsService(TreeCase):
    PATH = f"{HOME}/host-monitoring/app/alloy-talos/service-talos-logs.yaml"

    def test_deny_by_default_and_no_nodeport_passes(self):
        self.assertEqual(lk.talos_logs_service(), "talos-logs admits only the nodes")

    def test_open_default_source_range_fails(self):
        self.edit(self.PATH, "127.0.0.1/32", "0.0.0.0/0")
        self.assertIn("or the LAN can send Talos log lines", self.failure(lk.talos_logs_service))

    def test_allocated_nodeport_fails(self):
        self.edit(self.PATH, "allocateLoadBalancerNodePorts: false", "allocateLoadBalancerNodePorts: true")
        self.assertIn("must keep its deny-by-default source ranges and no NodePort", self.failure(lk.talos_logs_service))


class IngestServices(TreeCase):
    def test_no_nodeport_on_either_passes(self):
        self.assertEqual(lk.ingest_services(), "syslog and graphite listen only on the ingest address")

    def test_a_receiver_allocating_nodeports_fails_and_is_named(self):
        path = f"{HOME}/host-monitoring/app/graphite-exporter.yaml"
        self.edit(path, "  allocateLoadBalancerNodePorts: false\n", "")
        self.assertIn(f"{path} must not allocate NodePorts", self.failure(lk.ingest_services))


class IngestEntryPoint(TreeCase):
    ROUTES = f"{HOME}/monitoring/app/ingest/ingressroutes.yaml"
    RESTIC = f"{HOME}/restic-server/app/ingressroute.yaml"
    VALUES = f"{HOME}/traefik/app/values.yaml"

    def test_three_routes_and_two_defaults_pass(self):
        self.assertEqual(lk.ingest_entry_point(), "only the two write routes are on the ingest entry point")

    def test_another_route_listing_ingest_fails_and_is_shown(self):
        self.write(f"{HOME}/glance/app/ingressroute.yaml", 'spec:\n  entryPoints:\n  - "ingest"\n')
        message = self.failure(lk.ingest_entry_point)
        self.assertIn(f'{HOME}/glance/app/ingressroute.yaml:3:  - "ingest"', message)
        self.assertIn("skylab reaches every route on it over the tailnet.", message)

    def test_an_ingress_annotation_naming_ingest_fails(self):
        self.write(f"{HOME}/glance/app/ingress.yaml",
                   "    traefik.ingress.kubernetes.io/router.entrypoints: websecure,ingest\n")
        self.assertIn(f"{HOME}/glance/app/ingress.yaml:1:", self.failure(lk.ingest_entry_point))

    def test_an_entry_point_that_only_starts_with_ingest_passes(self):
        self.write(f"{HOME}/glance/app/ingressroute.yaml", "spec:\n  entryPoints:\n    - ingest-two\n")
        self.assertEqual(lk.ingest_entry_point(), "only the two write routes are on the ingest entry point")

    def test_a_third_write_route_fails(self):
        self.edit(self.ROUTES, "# `ingest` is the entry point\n", "spec:\n  entryPoints:\n    - ingest\n---\n")
        self.assertIn(f"only the two routes in {self.ROUTES}", self.failure(lk.ingest_entry_point))

    def test_restic_route_off_ingest_fails(self):
        self.edit(self.RESTIC, "    - ingest\n", "    - websecure\n")
        self.assertIn(f"and the one in {self.RESTIC} may name the ingest entry point", self.failure(lk.ingest_entry_point))

    def test_web_without_a_default_fails(self):
        self.edit(self.VALUES, "  web:\n    asDefault: true\n", "  web:\n    port: 8000\n")
        message = self.failure(lk.ingest_entry_point)
        self.assertIn(f"{self.VALUES} must set asDefault: true on web and websecure.", message)
        self.assertIn("a route that names none joins ingest.", message)

    def test_a_default_on_another_entry_point_does_not_count(self):
        self.edit(self.VALUES, "  websecure:\n    asDefault: true\n  uploads:\n",
                  "  websecure:\n    port: 8443\n  uploads:\n    asDefault: true\n")
        self.assertIn("must set asDefault: true on web and websecure", self.failure(lk.ingest_entry_point))

    def test_both_problems_are_reported_together(self):
        self.edit(self.RESTIC, "    - ingest\n", "    - websecure\n")
        self.edit(self.VALUES, "  web:\n    asDefault: true\n", "  web:\n    port: 8000\n")
        message = self.failure(lk.ingest_entry_point)
        self.assertIn("may name the ingest entry point", message)
        self.assertIn("must set asDefault: true", message)


class KubeComponentsRules(TreeCase):
    def test_identical_blocks_pass(self):
        self.assertEqual(lk.kube_components_rules(),
                         "kube_components drop rules identical in config.alloy and cluster.alloy")

    def test_differing_blocks_fail(self):
        self.edit(f"{HOME}/alloy/app/config/cluster.alloy", '"drop"', '"keep"')
        self.assertIn("kube_components differs between config.alloy and cluster.alloy",
                      self.failure(lk.kube_components_rules))

    def test_a_block_missing_from_both_fails(self):
        for name in ("config.alloy", "cluster.alloy"):
            self.write(f"{HOME}/alloy/app/config/{name}", "// nothing\n")
        self.assertIn("kubelet and the control plane drop the same families", self.failure(lk.kube_components_rules))


class GrafanaImageTags(TreeCase):
    PATH = f"{HOME}/monitoring/app/grafana/values.yaml"

    def test_one_tag_in_both_places_passes(self):
        self.assertEqual(lk.grafana_image_tags(), "Grafana and its plugin installer share one image tag")

    def test_differing_tags_fail_and_both_are_shown(self):
        self.edit(self.PATH, "grafana:1.2.3-distroless", "grafana:1.2.2-distroless")
        self.assertIn("image.tag (1.2.3-distroless) and the plugin installer's tag (1.2.2-distroless) differ",
                      self.failure(lk.grafana_image_tags))

    def test_no_image_tag_fails(self):
        self.write(self.PATH, "service:\n  tag: 1.2.3\nother: docker.io/grafana/grafana:1.2.3\n")
        self.assertIn("the plugin must install from Grafana's own image", self.failure(lk.grafana_image_tags))

    def test_a_tag_outside_the_image_block_is_not_read(self):
        self.edit(self.PATH, "initContainers:\n", "sidecar:\n  tag: 9.9.9\ninitContainers:\n")
        self.assertEqual(lk.grafana_image_tags(), "Grafana and its plugin installer share one image tag")


class GlanceIcons(TreeCase):
    CONFIG = f"{HOME}/glance/app/config/glance.yml"
    ICONS = f"{HOME}/glance/app/icons"

    def test_listed_local_icons_pass(self):
        self.assertEqual(lk.glance_icons(), "every Glance icon is served from the glance-icons ConfigMap")

    def test_a_cdn_icon_fails_and_its_line_is_shown(self):
        self.edit(self.CONFIG, "icon: auto-invert /assets/b.svg", "icon: auto-invert si:github")
        message = self.failure(lk.glance_icons)
        self.assertIn(f"{self.CONFIG} loads an icon from a CDN:", message)
        self.assertIn("5:      - icon: auto-invert si:github", message)
        self.assertIn('see docs/design/glance.md, "Icons".', message)

    def test_an_icon_with_no_file_fails(self):
        os.remove(f"{self.ICONS}/b.svg")
        self.assertIn("names /assets/b.svg, which is not a file listed in", self.failure(lk.glance_icons))

    def test_an_icon_missing_from_the_configmap_fails(self):
        self.edit(f"{self.ICONS}/kustomization.yaml", "      - a.svg\n", "")
        self.assertIn(f"names /assets/a.svg, which is not a file listed in {self.ICONS}/kustomization.yaml",
                      self.failure(lk.glance_icons))


class NoStrayManifest(TreeCase):
    def test_manifests_only_inside_cluster_trees_pass(self):
        self.assertEqual(lk.no_stray_manifest(),
                         "kubernetes/ holds no kustomization.yaml and no manifest outside clusters/*/")

    def test_a_kustomization_at_the_top_fails_and_is_named(self):
        self.write("kustomization.yaml", "resources: []\n")
        message = self.failure(lk.no_stray_manifest)
        self.assertIn("manifest outside a cluster tree: ./kustomization.yaml", message)
        self.assertIn("Flux generates a root for a path with no kustomization.yaml and would apply it.", message)

    def test_a_json_file_beside_the_trees_fails(self):
        self.write("clusters/shared.json", "{}\n")
        self.assertIn("./clusters/shared.json", self.failure(lk.no_stray_manifest))

    def test_a_yml_file_in_another_directory_fails(self):
        self.write("base/app/deployment.yml", "kind: Deployment\n")
        self.assertIn("./base/app/deployment.yml", self.failure(lk.no_stray_manifest))


class KustomizeBuilds(TreeCase):
    def test_a_directory_that_builds_passes(self):
        self.assertEqual(lk.kustomize_builds(f"{SKYLAB}/joelst/app"), f"kubectl kustomize {SKYLAB}/joelst/app builds")

    def test_a_directory_that_does_not_build_fails(self):
        self.assertIn("no directory clusters/skylab/absent/app", self.failure(lk.kustomize_builds, f"{SKYLAB}/absent/app"))

    def test_roots_and_app_directories_are_listed_in_the_shell_order(self):
        self.write(f"{SKYLAB}/joelst-site/app/kustomization.yaml", "resources: []\n")
        self.assertEqual(lk.build_directories(SKYLAB), [
            SKYLAB, f"{SKYLAB}/alloy/app", f"{SKYLAB}/cilium-policies/app", f"{SKYLAB}/cilium/app",
            f"{SKYLAB}/joelst-site/app", f"{SKYLAB}/joelst/app", f"{SKYLAB}/traefik/app"])


class Kustomize(unittest.TestCase):
    def kubectl(self, returncode, stdout="", stderr=""):
        done = subprocess.CompletedProcess([], returncode, stdout, stderr)
        return mock.patch.object(lk.subprocess, "run", return_value=done)

    def test_returns_what_kubectl_rendered(self):
        with self.kubectl(0, stdout="kind: Service\n") as run:
            self.assertEqual(lk.kustomize("clusters/x"), "kind: Service\n")
        self.assertEqual(run.call_args.args[0], ["kubectl", "kustomize", "clusters/x"])

    def test_a_failed_build_carries_the_error_kubectl_printed(self):
        with self.kubectl(1, stderr="error: no kustomization.yaml\n"), self.assertRaises(lk.Failure) as caught:
            lk.kustomize("clusters/x")
        self.assertIn("kubectl kustomize clusters/x", str(caught.exception))
        self.assertIn("error: no kustomization.yaml", str(caught.exception))


class SkylabNodeportBind(TreeCase):
    PATH = f"{SKYLAB}/cilium/app/values.yaml"

    def test_loopback_only_passes(self):
        self.assertEqual(lk.skylab_nodeport_bind(), "skylab's Cilium binds NodePorts to 127.0.0.0/8 only")

    def test_a_second_address_fails(self):
        self.edit(self.PATH, '["127.0.0.0/8"]', '["127.0.0.0/8", "10.0.0.0/8"]')
        message = self.failure(lk.skylab_nodeport_bind)
        self.assertIn(f'{self.PATH} must set nodePort.addresses to exactly ["127.0.0.0/8"].', message)
        self.assertIn("where Cilium answers before the Talos firewall.", message)

    def test_addresses_under_another_key_fail(self):
        self.edit(self.PATH, 'nodePort:\n  addresses: ["127.0.0.0/8"]\n',
                  'nodePort:\n  enabled: true\nother:\n  addresses: ["127.0.0.0/8"]\n')
        self.assertIn("must set nodePort.addresses", self.failure(lk.skylab_nodeport_bind))

    def test_a_second_nodeport_key_fails(self):
        self.edit(self.PATH, "securityContext:\n", "nodePort:\n  enabled: true\nsecurityContext:\n")
        self.assertIn("must set nodePort.addresses", self.failure(lk.skylab_nodeport_bind))


class SkylabPublicEntryPoint(TreeCase):
    PATH = f"{SKYLAB}/traefik/app/values.yaml"
    INTERNAL = "    expose:\n      default: false\n      internal: true\n"

    def test_an_internal_only_public_port_passes(self):
        self.assertEqual(lk.skylab_public_entry_point(), "skylab's public entry point is internal-only, not a default, and carries the bouncer")

    def test_a_missing_public_port_fails(self):
        self.edit(self.PATH, "  public:\n", "  other:\n")
        self.assertIn(f"{self.PATH} must define a public entry point", self.failure(lk.skylab_public_entry_point))

    def test_a_public_port_exposed_on_the_default_service_fails(self):
        self.edit(self.PATH, "      default: false\n", "      default: true\n")
        message = self.failure(lk.skylab_public_entry_point)
        self.assertIn("public must be exposed on the internal Service only", message)
        self.assertIn("the default Service is a NodePort", message)

    def test_a_public_port_with_a_nodeport_fails(self):
        self.edit(self.PATH, "    exposedPort: 80\n", "    exposedPort: 80\n    nodePort: 30446\n")
        self.assertIn("public must be exposed on the internal Service only", self.failure(lk.skylab_public_entry_point))

    def test_a_default_public_port_fails(self):
        self.edit(self.PATH, "    port: 8200\n", "    port: 8200\n    asDefault: true\n")
        message = self.failure(lk.skylab_public_entry_point)
        self.assertIn("public must not be a default entry point", message)
        self.assertIn("a tailnet route would join the public path", message)

    def test_a_public_port_without_the_bouncer_fails(self):
        self.edit(self.PATH, "        - traefik-crowdsec-bouncer@kubernetescrd\n", "        - other@kubernetescrd\n")
        message = self.failure(lk.skylab_public_entry_point)
        self.assertIn("public must carry traefik-crowdsec-bouncer@kubernetescrd", message)
        self.assertIn("every public route is judged by CrowdSec", message)

    def test_settings_after_the_ports_block_do_not_count(self):
        self.edit(self.PATH, self.INTERNAL, "")
        self.edit(self.PATH, "providers:\n", "providers:\n" + self.INTERNAL)
        self.assertIn("public must be exposed on the internal Service only", self.failure(lk.skylab_public_entry_point))


class SkylabMetadataDeny(TreeCase):
    APP = f"{SKYLAB}/cilium-policies/app"
    MISSING = "skylab has no Flux-applied CiliumClusterwideNetworkPolicy denying every endpoint egress to 169.254.0.0/16."

    def test_a_listed_cluster_wide_deny_passes(self):
        self.assertEqual(lk.skylab_metadata_deny(), "skylab's metadata-service deny is applied by Flux")

    def test_a_layer_flux_does_not_apply_fails(self):
        self.edit(f"{SKYLAB}/kustomization.yaml", "  - cilium-policies/ks.yaml\n", "")
        message = self.failure(lk.skylab_metadata_deny)
        self.assertIn(self.MISSING, message)
        self.assertIn("cluster CA keys included, off the metadata service.", message)

    def test_a_namespaced_policy_fails(self):
        self.renders[self.APP] = METADATA_DENY.replace("CiliumClusterwideNetworkPolicy", "CiliumNetworkPolicy")
        self.assertIn(self.MISSING, self.failure(lk.skylab_metadata_deny))

    def test_a_policy_over_some_endpoints_fails(self):
        self.renders[self.APP] = METADATA_DENY.replace("endpointSelector: {}", NARROW)
        self.assertIn(self.MISSING, self.failure(lk.skylab_metadata_deny))

    def test_another_range_fails(self):
        self.renders[self.APP] = METADATA_DENY.replace("169.254.0.0/16", "169.254.169.254/32")
        self.assertIn(self.MISSING, self.failure(lk.skylab_metadata_deny))

    def test_the_range_under_an_allow_rule_fails(self):
        self.renders[self.APP] = METADATA_DENY.replace("egressDeny:", "egress:")
        self.assertIn(self.MISSING, self.failure(lk.skylab_metadata_deny))

    def test_the_deny_split_over_two_documents_fails(self):
        narrow = METADATA_DENY.replace("endpointSelector: {}", NARROW)
        other = METADATA_DENY.replace("169.254.0.0/16", "192.0.2.0/24")
        self.renders[self.APP] = f"{narrow}---\n{other}"
        self.assertIn(self.MISSING, self.failure(lk.skylab_metadata_deny))


class SkylabEgressPolicy(TreeCase):
    APP = f"{SKYLAB}/joelst/app"
    MISSING = f"{SKYLAB}/joelst has no default-deny egress CiliumNetworkPolicy over its whole namespace."

    def test_a_namespace_wide_egress_policy_passes(self):
        self.assertEqual(lk.skylab_egress_policy("joelst"), "skylab's joelst carries a default-deny egress policy")

    def test_a_layer_that_does_not_exist_is_skipped(self):
        self.assertIsNone(lk.skylab_egress_policy("metachat"))

    def test_no_policy_fails(self):
        self.renders[self.APP] = "kind: Service\nmetadata:\n  namespace: joelst\nspec:\n  type: ClusterIP\n"
        message = self.failure(lk.skylab_egress_policy, "joelst")
        self.assertIn(self.MISSING, message)
        self.assertIn("it keeps the app off the tailnet, the metadata service and every port it does not need.", message)

    def test_a_policy_in_another_namespace_fails(self):
        self.renders[self.APP] = egress_policy("other")
        self.assertIn(self.MISSING, self.failure(lk.skylab_egress_policy, "joelst"))

    def test_a_policy_over_some_endpoints_fails(self):
        self.renders[self.APP] = egress_policy("joelst").replace("endpointSelector: {}", NARROW)
        self.assertIn(self.MISSING, self.failure(lk.skylab_egress_policy, "joelst"))

    def test_a_policy_with_no_egress_rule_fails(self):
        self.renders[self.APP] = egress_policy("joelst").replace("  egress:\n", "  ingress:\n")
        self.assertIn(self.MISSING, self.failure(lk.skylab_egress_policy, "joelst"))

    def test_a_policy_that_turns_default_deny_off_fails(self):
        self.renders[self.APP] = egress_policy("joelst") + "  enableDefaultDeny:\n    egress: false\n"
        self.assertIn(self.MISSING, self.failure(lk.skylab_egress_policy, "joelst"))

    def test_a_policy_that_turns_only_ingress_default_deny_off_passes(self):
        self.renders[self.APP] = egress_policy("joelst") + "  enableDefaultDeny:\n    ingress: false\n"
        self.assertEqual(lk.skylab_egress_policy("joelst"), "skylab's joelst carries a default-deny egress policy")

    def test_a_cluster_wide_policy_does_not_count(self):
        self.renders[self.APP] = egress_policy("joelst").replace("CiliumNetworkPolicy", "CiliumClusterwideNetworkPolicy")
        self.assertIn(self.MISSING, self.failure(lk.skylab_egress_policy, "joelst"))


class SkylabNoPublishedService(TreeCase):
    def test_cluster_ip_services_pass(self):
        self.assertEqual(lk.skylab_no_published_service(), f"no NodePort or LoadBalancer Service under {SKYLAB}")

    def test_a_nodeport_service_in_a_layer_fails_and_is_named(self):
        self.renders[f"{SKYLAB}/joelst/app"] = egress_policy("joelst").replace("type: ClusterIP", "type: NodePort")
        message = self.failure(lk.skylab_no_published_service)
        self.assertIn(f"{SKYLAB}/joelst/app declares a NodePort or LoadBalancer Service.", message)
        self.assertIn("cloudflared dials out and coturn is on hostNetwork.", message)

    def test_a_loadbalancer_service_in_the_root_fails(self):
        self.renders[SKYLAB] = "kind: Service\nspec:\n  type: LoadBalancer\n"
        self.assertIn(f"{SKYLAB} declares a NodePort or LoadBalancer Service.", self.failure(lk.skylab_no_published_service))

    def test_another_kind_with_that_type_passes(self):
        self.renders[SKYLAB] = "kind: Gateway\nspec:\n  type: NodePort\n---\n---\nkind: Service\nspec:\n  clusterIP: None\n"
        self.assertEqual(lk.skylab_no_published_service(), f"no NodePort or LoadBalancer Service under {SKYLAB}")


class FluxPaths(TreeCase):
    def test_paths_inside_the_tree_pass(self):
        self.assertEqual(lk.flux_paths(HOME), f"every Flux path in {HOME} stays inside ./kubernetes/{HOME}")

    def test_a_layer_pointing_at_the_other_tree_fails_and_is_shown(self):
        self.edit(f"{HOME}/cilium/ks.yaml", f"./kubernetes/{HOME}/cilium/app", f"./kubernetes/{SKYLAB}/cilium/app")
        message = self.failure(lk.flux_paths, HOME)
        self.assertIn(f"Flux path outside ./kubernetes/{HOME}:", message)
        self.assertIn(f"{HOME}/cilium/ks.yaml:  path: ./kubernetes/{SKYLAB}/cilium/app", message)

    def test_a_tree_whose_name_only_starts_the_same_fails(self):
        self.edit(f"{HOME}/cilium/ks.yaml", f"./kubernetes/{HOME}/cilium/app", f"./kubernetes/{HOME}-two/cilium/app")
        self.assertIn(f"Flux path outside ./kubernetes/{HOME}:", self.failure(lk.flux_paths, HOME))

    def test_a_sync_that_leaves_the_tree_fails(self):
        self.edit(f"{SKYLAB}/flux-system/gotk-sync.yaml", f"./kubernetes/{SKYLAB}", "./kubernetes")
        self.assertIn(f"{SKYLAB}/flux-system/gotk-sync.yaml:  path: ./kubernetes", self.failure(lk.flux_paths, SKYLAB))

    def test_a_sync_of_one_layer_fails(self):
        self.edit(f"{SKYLAB}/flux-system/gotk-sync.yaml", f"./kubernetes/{SKYLAB}", f"./kubernetes/{SKYLAB}/cilium")
        self.assertEqual(self.failure(lk.flux_paths, SKYLAB),
                         f"{SKYLAB}/flux-system/gotk-sync.yaml does not sync ./kubernetes/{SKYLAB}.")


class SecretsUseStringData(TreeCase):
    def test_string_data_passes(self):
        self.assertEqual(lk.secrets_use_string_data(), "every *.sops.yaml Secret uses stringData")

    def test_data_fails_and_the_file_is_named(self):
        self.write(f"{SKYLAB}/joelst/app/secret.sops.yaml", "kind: Secret\ndata:\n    K: ENC[x]\n")
        message = self.failure(lk.secrets_use_string_data)
        self.assertIn(f"Secret uses data: (needs base64):./{SKYLAB}/joelst/app/secret.sops.yaml", message)
        self.assertIn("a raw value under data: fails the Flux apply.", message)


class JsonParses(TreeCase):
    def test_valid_json_passes(self):
        self.assertEqual(lk.json_parses(), "every *.json parses")

    def test_invalid_json_fails_and_is_named(self):
        self.write(f"{HOME}/monitoring/app/dashboards/broken.json", '{"panels": [}\n')
        self.assertEqual(self.failure(lk.json_parses), f"{HOME}/monitoring/app/dashboards/broken.json is not valid JSON.")


class ValuesTargetPathLiteral(TreeCase):
    PATH = f"{SKYLAB}/joelst/app/helmrelease.yaml"
    RELEASE = ("kind: HelmRelease\nspec:\n  valuesFrom:\n    - kind: ConfigMap\n      name: values\n"
               "    - kind: ConfigMap\n      name: values\n      valuesKey: a.yaml\n"
               "      targetPath: config.a\\.yaml\n      literal: true\n")

    def test_a_literal_target_path_passes(self):
        self.write(self.PATH, self.RELEASE)
        self.assertEqual(lk.values_target_path_literal(), "every HelmRelease targetPath value is literal")

    def test_a_target_path_without_literal_fails_and_is_named(self):
        self.write(self.PATH, self.RELEASE.replace("      literal: true\n", ""))
        message = self.failure(lk.values_target_path_literal)
        self.assertIn(f"{self.PATH}: targetPath config.a\\.yaml must set literal: true.", message)
        self.assertIn("Helm's --set syntax splits a file at every comma", message)

    def test_another_kind_is_ignored(self):
        self.write(self.PATH, self.RELEASE.replace("HelmRelease", "Kustomization").replace("      literal: true\n", ""))
        self.assertEqual(lk.values_target_path_literal(), "every HelmRelease targetPath value is literal")


class Main(TreeCase):
    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = lk.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_a_good_tree_exits_0_with_every_line_in_order(self):
        code, out, err = self.run_main(self.root)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out.splitlines(), [
            ">> every versions.env version is annotated for Renovate",
            f">> {HOME}/flux-system/gotk-components.yaml at v1.2.3",
            f">> {HOME}/cilium/app/ocirepository.yaml at 1.0.0",
            f">> {SKYLAB}/flux-system/gotk-components.yaml at v1.2.3",
            f">> {SKYLAB}/cilium/app/ocirepository.yaml at 1.0.0",
            ">> every Alloy HelmRelease at chart 2.0.0",
            ">> talos-logs admits only the nodes",
            ">> syslog and graphite listen only on the ingest address",
            ">> only the two write routes are on the ingest entry point",
            ">> kube_components drop rules identical in config.alloy and cluster.alloy",
            ">> Grafana and its plugin installer share one image tag",
            ">> every Glance icon is served from the glance-icons ConfigMap",
            ">> kubernetes/ holds no kustomization.yaml and no manifest outside clusters/*/",
            f">> kubectl kustomize {HOME} builds",
            f">> kubectl kustomize {HOME}/alloy/app builds",
            f">> kubectl kustomize {HOME}/cilium/app builds",
            f">> kubectl kustomize {HOME}/cluster-secrets/app builds",
            f">> kubectl kustomize {HOME}/glance/app builds",
            f">> kubectl kustomize {HOME}/host-monitoring/app builds",
            f">> kubectl kustomize {HOME}/monitoring/app builds",
            f">> kubectl kustomize {HOME}/restic-server/app builds",
            f">> kubectl kustomize {HOME}/traefik/app builds",
            f">> kubectl kustomize {SKYLAB} builds",
            f">> kubectl kustomize {SKYLAB}/alloy/app builds",
            f">> kubectl kustomize {SKYLAB}/cilium-policies/app builds",
            f">> kubectl kustomize {SKYLAB}/cilium/app builds",
            f">> kubectl kustomize {SKYLAB}/joelst/app builds",
            f">> kubectl kustomize {SKYLAB}/traefik/app builds",
            ">> skylab's Cilium binds NodePorts to 127.0.0.0/8 only",
            ">> skylab's metadata-service deny is applied by Flux",
            ">> skylab's joelst carries a default-deny egress policy",
            ">> skylab's alloy carries a default-deny egress policy",
            ">> skylab's traefik carries a default-deny egress policy",
            f">> no NodePort or LoadBalancer Service under {SKYLAB}",
            ">> skylab's public entry point is internal-only, not a default, and carries the bouncer",
            f">> every Flux path in {HOME} stays inside ./kubernetes/{HOME}",
            f">> every Flux path in {SKYLAB} stays inside ./kubernetes/{SKYLAB}",
            ">> every HelmRelease targetPath value is literal",
            ">> every *.sops.yaml Secret uses stringData",
            ">> every *.json parses",
        ])

    def test_every_failure_is_reported_before_exit_1(self):
        self.edit(f"{HOME}/flux-system/gotk-components.yaml", "v1.2.3", "v1.2.2")
        self.write(f"{HOME}/cluster-secrets/broken.json", "{")
        code, out, err = self.run_main(self.root)
        self.assertEqual(code, 1)
        self.assertIn("is not at v1.2.3; run 'make generate'.", err)
        self.assertIn("broken.json is not valid JSON.", err)
        self.assertIn("lint-kubernetes: 2 failed.", err)
        self.assertIn(">> every Alloy HelmRelease at chart 2.0.0", out)
        self.assertNotIn(">> every *.json parses", out)

    def test_a_file_a_guard_reads_going_missing_fails_that_guard(self):
        os.remove(f"{HOME}/monitoring/app/grafana/values.yaml")
        code, out, err = self.run_main(self.root)
        self.assertEqual(code, 1)
        self.assertIn(f"{HOME}/monitoring/app/grafana/values.yaml", err)
        self.assertIn("lint-kubernetes: 1 failed.", err)

    def test_a_render_that_is_not_yaml_fails_its_guard(self):
        self.renders[f"{SKYLAB}/joelst/app"] = "kind: [unclosed\n"
        code, out, err = self.run_main(self.root)
        self.assertEqual(code, 1)
        self.assertNotIn(">> skylab's joelst carries", out)
        self.assertIn(">> skylab's alloy carries a default-deny egress policy", out)

    def test_no_cluster_tree_exits_1(self):
        empty = os.path.join(self.root, "empty")
        os.makedirs(os.path.join(empty, "kubernetes", "clusters"))
        self.write(os.path.join(empty, "versions.env"), GOOD["versions.env"])
        code, out, err = self.run_main(empty)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("no clusters/* tree found.", err)

    def test_two_arguments_print_the_usage(self):
        with self.assertRaises(SystemExit) as caught:
            lk.main(["a", "b"])
        self.assertIn("scripts/lint-kubernetes [repo-root]", str(caught.exception))

    def test_no_argument_lints_the_repository_holding_the_script(self):
        self.assertEqual(lk.repo_root([]), os.path.dirname(HERE))


if __name__ == "__main__":
    unittest.main()
