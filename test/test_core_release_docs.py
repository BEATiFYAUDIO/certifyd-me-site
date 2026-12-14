import copy
import hashlib
import importlib.util
import json
import re
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("core_release_docs", ROOT / "scripts/sync-core-release.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class CoreReleaseDocsTest(unittest.TestCase):
    def setUp(self):
        self.data = json.loads((ROOT / "core/release/current.json").read_text())

    def test_current_manifest_and_generated_pages(self):
        module.validate(self.data)
        self.assertEqual((ROOT / "core/guide/index.html").read_text(), module.generated_guide(self.data))
        self.assertEqual((ROOT / "downloads/index.html").read_text(),
                         module.generated_downloads((ROOT / "downloads/index.html").read_text(), self.data))

    def test_new_release_requires_instruction_review(self):
        changed = copy.deepcopy(self.data)
        changed["releaseTag"] = "v0.1.0-beta.28"
        changed["releaseUrl"] = "https://github.com/BEATiFYAUDIO/contentbox/releases/tag/v0.1.0-beta.28"
        with self.assertRaisesRegex(ValueError, "explicit review"):
            module.validate(changed)

    def test_wrong_architecture_or_filename_fails(self):
        changed = copy.deepcopy(self.data)
        changed["assets"][0]["filename"] = changed["assets"][0]["filename"].replace("win-x64", "win-arm64")
        with self.assertRaisesRegex(ValueError, "platform/architecture/filename"):
            module.validate(changed)

    def test_signed_windows_preserves_legacy_download_and_checksums(self):
        changed = copy.deepcopy(self.data)
        windows = changed["assets"][0]
        windows["filename"] = windows["filename"].replace("-signed.exe", ".exe")
        windows["url"] = windows["url"].replace("-signed.exe", ".exe")
        original = copy.deepcopy(windows)
        windows["filename"] = windows["filename"].replace(".exe", "-signed.exe")
        windows["url"] = windows["url"].replace(".exe", "-signed.exe")
        windows["sha256"] = "a" * 64
        module.validate(changed)
        guide = module.generated_guide(changed)
        self.assertIn("digitally signed by Darryl A Hillock", guide)
        self.assertNotIn("Windows installers are unsigned", guide)
        self.assertIn("SHA256SUMS-windows-signed.txt", guide)
        assets = [{"name": x["filename"], "digest": "sha256:" + x["sha256"],
                   "size": int(x["size"].replace(",", "").split()[0])}
                  for x in changed["assets"] + [original]]
        assets += [{"name": name, "browser_download_url": name}
                   for name in ["SHA256SUMS.txt", "SHA256SUMS-windows-signed.txt"]]
        release = {"tag_name": changed["releaseTag"], "body": "`" + changed["sourceCommit"] + "`", "assets": assets}
        old_sums = "\n".join(x["sha256"] + "  " + x["filename"] for x in [original] + self.data["assets"][1:])
        signed_sum = windows["sha256"] + "  " + windows["filename"]
        for newline in ["\n", "\r\n"]:
            with self.subTest(newline=repr(newline)), patch.object(module, "latest_core_release", return_value=release), patch.object(module, "fetch_text", side_effect=[old_sums.replace("\n", newline) + newline, signed_sum + newline]):
                module.verify_remote(changed)
        with patch.object(module, "latest_core_release", return_value=release), patch.object(module, "fetch_text", side_effect=[old_sums, "b" * 64 + "  " + windows["filename"]]):
            with self.assertRaisesRegex(ValueError, "SHA256SUMS.txt differs"):
                module.verify_remote(changed)

    def test_portable_command_cannot_replace_deb_instruction(self):
        changed = copy.deepcopy(self.data)
        changed["guide"]["instructions"]["linuxDeb"] = "Extract the archive and run ./start.sh"
        with self.assertRaisesRegex(ValueError, "distinguish"):
            module.validate(changed)

    def test_walkthrough_images_are_explicitly_historical(self):
        guide = module.generated_guide(self.data)
        self.assertNotIn("<img src=\"images/", guide)
        self.assertNotIn("install-desktop.sh", guide)
        self.assertIn("<!--email_off-->name@wallet.example<!--/email_off-->", guide)
        self.assertIn("Beta 20 archive", guide)
        figures = re.findall(r'<figure[^>]*>[\s\S]*?</figure>', guide)
        self.assertGreater(len(figures), 15)
        for figure in figures:
            self.assertIn('data-screenshot-release="v0.1.0-beta.20"', figure)
            self.assertIn("Beta 20 reference.", figure)
        for path in re.findall(r'(?:src|href)="(/core/guide/images/[^\"]+)"', guide):
            self.assertTrue((ROOT / path.lstrip("/")).is_file(), path)

    def test_release_sync_preserves_full_walkthrough(self):
        guide = (ROOT / "core/guide/index.html").read_text()
        changed = copy.deepcopy(self.data)
        changed["releaseTag"] = "v0.1.0-beta.28"
        changed["guide"]["instructions"]["owner"] = "Reviewed new owner instruction"
        authored = guide.replace("Your work. Your page. Your audience.", "An authored guide heading")
        updated = module.generated_guide(changed, authored)
        self.assertIn("An authored guide heading", updated)
        self.assertIn('content="0.1.0-beta.28"', updated)
        self.assertIn("Reviewed new owner instruction", updated)
        for hook in ['id="search"', 'id="search-results"', 'id="journey-card"',
                     'data-path-choice="basic"', 'data-path-choice="creator"',
                     'data-path-choice="node"', 'certifyd_logo_transparent.svg']:
            self.assertIn(hook, updated)
        topic_ids = lambda text: re.findall(r'<section class="topic" id="([^"]+)"', text)
        authored_topics = topic_ids(authored)
        self.assertGreaterEqual(len(authored_topics), 30)
        self.assertEqual(len(authored_topics), len(set(authored_topics)))
        self.assertIn("ar-authorization", authored_topics)
        self.assertEqual(authored_topics, topic_ids(updated))
        self.assertEqual(len(authored_topics), len(re.findall(r'class="topic"', updated)))
        strip = lambda text: re.sub(
            r'(?:<!--|/\*) CORE_RELEASE:(\S+):BEGIN (?:-->|\*/)[\s\S]*?'
            r'(?:<!--|/\*) CORE_RELEASE:\1:END (?:-->|\*/)', '', text)
        self.assertEqual(strip(authored), strip(updated))
        self.assertEqual(updated, module.generated_guide(changed, updated))

    def test_release_sync_refuses_missing_duplicate_or_malformed_regions(self):
        guide = (ROOT / "core/guide/index.html").read_text()
        begin = '<!-- CORE_RELEASE:installation:BEGIN -->'
        end = '<!-- CORE_RELEASE:installation:END -->'
        for broken in [guide.replace(begin, ''), guide + begin,
                       guide.replace(begin, '__BEGIN__').replace(end, begin).replace('__BEGIN__', end)]:
            with self.subTest(broken=broken[-70:]):
                with self.assertRaisesRegex(ValueError, "Guide release region"):
                    module.generated_guide(self.data, broken)

    def test_historical_screenshot_is_not_current_release_evidence(self):
        changed = copy.deepcopy(self.data)
        path = "core/guide/images/first-run-address.png"
        changed["guide"]["screenshotStatus"] = "reviewed"
        changed["guide"]["screenshots"] = [{
            "path": path, "releaseTag": "v0.1.0-beta.20",
            "caption": "Historical dashboard", "reviewedBy": "test",
            "sha256": hashlib.sha256((ROOT / path).read_bytes()).hexdigest(),
        }]
        with self.assertRaisesRegex(ValueError, "release provenance"):
            module.validate(changed)

    def test_creator_path_continues_after_basic_setup(self):
        guide = module.generated_guide(self.data)
        creator = re.search(r'creator:\s*\[([\s\S]*?)\n\s*\],\s*node:', guide).group(1)
        ids = [topic for group in re.findall(r'ids:\[([^\]]+)\]', creator)
               for topic in re.findall(r"'([^']+)'", group)]
        self.assertEqual(["named", "provider"], ids[:2])
        for basic_step in ["install", "owner", "public", "wallet", "profile", "picture",
                           "proof", "works", "library-first", "works-tab", "library", "audience"]:
            self.assertNotIn(basic_step, ids)
        self.assertLess(ids.index("provider"), ids.index("release"))
        self.assertLess(ids.index("splits"), ids.index("release"))
        self.assertEqual(len(ids), len(set(ids)))
        node = re.search(r'node:\s*\[([\s\S]*?)\n\s*\]\n\s*};', guide).group(1)
        node_ids = [topic for group in re.findall(r'ids:\[([^\]]+)\]', node)
                    for topic in re.findall(r"'([^']+)'", group)]
        self.assertEqual(["named", "lightning", "node-provider", "node-network", "console"], node_ids[:5])
        self.assertNotIn("install", node_ids)
        self.assertNotIn("owner", node_ids)
        self.assertNotIn("provider", node_ids)
        self.assertEqual(len(node_ids), len(set(node_ids)))
        self.assertIn("select(activeIds()[0],false)", guide)

    def test_node_walkthrough_distinguishes_credentials_provider_and_admission(self):
        guide = module.generated_guide(self.data)
        section = lambda name: re.search(
            r'<section class="topic" id="' + name + r'"[\s\S]*?</section>', guide).group(0)
        lightning = section("lightning")
        for anchor in ["lightning-endpoint", "lightning-macaroon", "lightning-tls",
                       "lightning-test", "lightning-readiness"]:
            self.assertIn('id="' + anchor + '" data-nav-label=', lightning)
        for field in ["LND REST URL", "Network", "Macaroon (.macaroon)",
                      "Macaroon path (optional)", "TLS cert (.pem/.crt, optional)",
                      "TLS cert path (optional)", "Auto-detect", "Test", "Save",
                      "receive ready"]:
            self.assertIn(field, lightning)
        self.assertIn("Core’s installer does not install Bitcoin or LND", lightning)
        self.assertIn("does not save your configuration", lightning)
        provider = section("node-provider")
        for text in ["Network Participation Mode", "Effective", "local node services are authoritative",
                     "optional, not required for readiness", "Provider Node ID", "Provider URL",
                     "Provider Profile ID", "Provider Public Key"]:
            self.assertIn(text, provider)
        admission = section("node-network")
        for text in ["https://network.certifyd.me/join", "/api/network/nodes",
                     "Check Node Eligibility", "Request Listing on GitHub",
                     "not automatic registration", "Test fan network readiness",
                     "Submit to Fan Network", "Opening the issue does not complete admission"]:
            self.assertIn(text, admission)
        console = section("console")
        for text in ["Creator Scope", "Sale (buyer payment)", "Paid (remitted execution)",
                     "not a completed payout"]:
            self.assertIn(text, console)
        for name in ["lightning", "node-provider", "node-network", "console"]:
            self.assertGreaterEqual(len(re.findall(r'<h3 id="[^"]+" data-nav-label=', section(name))), 3)

    def test_guide_sidebar_and_domain_setup_are_self_contained(self):
        guide = module.generated_guide(self.data)
        sidebar = re.search(r'<aside class="side"[\s\S]*?</aside>', guide).group(0)
        self.assertEqual({"basic", "creator", "node"},
                         set(re.findall(r'data-path-choice="([^"]+)"', sidebar)))
        self.assertIn('id="topic-nav"', sidebar)
        self.assertIn('id="guide-outline"', sidebar)
        named = re.search(r'<section class="topic" id="named"[\s\S]*?</section>', guide).group(0)
        self.assertGreaterEqual(len(re.findall(r"<h3\b", named)), 4)
        self.assertIn("http://127.0.0.1:4010", named)
        self.assertIn("PRIVATE DASHBOARD", named)
        self.assertIn("127.0.0.1:4000", named)
        self.assertIn("Enable sharing", named)
        self.assertIn("/core/tunnel-setup/", named)

    def test_archive_images_exist_and_are_not_current_release_evidence(self):
        archived = (ROOT / "core/guide/archive/v0.1.0-beta.20/index.html").read_text()
        self.assertIn("Historical Beta 20 archive", archived)
        self.assertIn('content="noindex"', archived)
        for path in re.findall(r'(?:src|href)="(/core/guide/images/[^"]+)"', archived):
            self.assertTrue((ROOT / path.lstrip("/")).is_file(), path)

    def test_live_guide_requires_reviewed_content_even_when_version_matches(self):
        downloads = (ROOT / "downloads/index.html").read_text()
        reviewed_guide = module.generated_guide(self.data)
        beacon = '<script type="module" src="https://static.cloudflareinsights.com/beacon.min.js/test" data-cf-beacon=\'{}\'></script>\n'
        deployed_guide = reviewed_guide.replace("</body>", beacon + "</body>")
        stale_guide = reviewed_guide.replace(
            "On a Debian-compatible desktop, open the matching .deb with the graphical package installer",
            "Extract the Linux archive and run ./install-desktop.sh",
        ).replace("</body>", beacon + "</body>")
        self.assertNotEqual(stale_guide, reviewed_guide)
        self.assertIn('content="0.1.0-beta.27"', stale_guide)
        with patch.object(module, "fetch_text", side_effect=[downloads, deployed_guide]):
            module.verify_live(self.data)
        consumed_comments = deployed_guide.replace("<!--email_off-->", "").replace("<!--/email_off-->", "")
        with patch.object(module, "fetch_text", side_effect=[downloads, consumed_comments]):
            module.verify_live(self.data)
        misplaced_beacon = reviewed_guide.replace("</footer>\n", "</footer>\n" + beacon)
        with patch.object(module, "fetch_text", side_effect=[downloads, misplaced_beacon]):
            with self.assertRaisesRegex(ValueError, "Published guide content differs"):
                module.verify_live(self.data)
        with patch.object(module, "fetch_text", side_effect=[downloads, stale_guide]):
            with self.assertRaisesRegex(ValueError, "Published guide content differs"):
                module.verify_live(self.data)
        unexpected_script = reviewed_guide.replace("</footer>\n", "</footer>\n<script src=\"/unreviewed.js\"></script>\n")
        with patch.object(module, "fetch_text", side_effect=[downloads, unexpected_script]):
            with self.assertRaisesRegex(ValueError, "Published guide content differs"):
                module.verify_live(self.data)


if __name__ == "__main__":
    unittest.main()
