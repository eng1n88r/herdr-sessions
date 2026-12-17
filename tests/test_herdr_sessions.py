import importlib.machinery
import importlib.util
import io
import json
import os
import stat
import tempfile
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT_PATH = os.path.join(REPO_ROOT, "herdr-sessions")

loader = importlib.machinery.SourceFileLoader("herdr_sessions", SCRIPT_PATH)
spec = importlib.util.spec_from_loader("herdr_sessions", loader)
hs = importlib.util.module_from_spec(spec)
loader.exec_module(hs)


class ClaudeArgsTests(unittest.TestCase):
    def test_drops_session_identity_flags_including_equals_syntax(self):
        argv = [
            "claude",
            "--dangerously-skip-permissions",
            "--resume", "abc-123",
            "--resume=def-456",
            "-r", "xyz",
            "--continue",
            "-c",
            "--session-id=1111",
            "--fork-session",
            "--model", "opus",
            "--reply-on-resume",
        ]
        self.assertEqual(hs.claude_args(argv), ["--dangerously-skip-permissions", "--model", "opus"])


class PaneSessionTests(unittest.TestCase):
    def test_title_fallback_does_not_force_dangerously_skip_permissions(self):
        pane = {
            "pane_id": "w1:p1",
            "agent": "claude",
            "cwd": "/tmp/proj",
            "foreground_cwd": "/tmp/proj",
            "terminal_title_stripped": "MySession",
        }
        sessions = {
            999: {
                "pid": 999,
                "kind": "interactive",
                "cwd": "/tmp/proj",
                "name": "MySession",
                "sessionId": "12345678-aaaa-bbbb-cccc-1234567890ab",
            }
        }
        with mock.patch.object(hs, "herdr", return_value={"process_info": {"foreground_processes": []}}):
            rec, args = hs.pane_session(pane, sessions)
        self.assertEqual(rec["sessionId"], "12345678-aaaa-bbbb-cccc-1234567890ab")
        self.assertEqual(args, [])


class SplitTreeTests(unittest.TestCase):
    def test_l_shaped_three_pane_layout_reconstructs_directions_and_ratios(self):
        panes = [
            {"cwd": "/tmp", "rect": {"x": 0, "y": 0, "width": 60, "height": 40}},
            {"cwd": "/tmp", "rect": {"x": 60, "y": 0, "width": 40, "height": 20}},
            {"cwd": "/tmp", "rect": {"x": 60, "y": 20, "width": 40, "height": 20}},
        ]
        root_idx, steps = hs.plan_tab_splits({"panes": panes}, existing_count=1, fresh_tab=True)
        self.assertEqual(root_idx, 0)
        self.assertEqual(steps, [
            (0, 1, "right", 0.6),
            (1, 2, "down", 0.5),
        ])

    def test_swapped_left_pane_supported_on_fresh_tab(self):
        panes = [
            {"cwd": "/tmp", "rect": {"x": 50, "y": 0, "width": 50, "height": 40}},
            {"cwd": "/tmp", "rect": {"x": 0, "y": 0, "width": 50, "height": 40}},
        ]
        root_idx, steps = hs.plan_tab_splits({"panes": panes}, existing_count=1, fresh_tab=True)
        self.assertEqual(root_idx, 1)
        self.assertEqual(steps, [(1, 0, "right", 0.5)])

    def test_missing_rects_falls_back_to_right_splits(self):
        panes = [{"cwd": "/tmp"}, {"cwd": "/tmp"}, {"cwd": "/tmp"}]
        root_idx, steps = hs.plan_tab_splits({"panes": panes}, existing_count=1, fresh_tab=False)
        self.assertEqual(root_idx, 0)
        self.assertEqual(steps, [(0, 1, "right", None), (0, 2, "right", None)])


class MetadataAndSanitizationTests(unittest.TestCase):
    def test_session_metadata_reads_backwards_past_large_tail_and_strips_escapes(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = os.path.join(tmp, "-tmp-demo")
            os.makedirs(proj)
            sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
            jpath = os.path.join(proj, sid + ".jsonl")
            records = [
                {"type": "user", "message": {"content": "old prompt"}},
                {"type": "assistant", "message": {"model": "claude-fable-5-1"}},
                {"type": "user", "message": {"content": "\x1b]0;pwned\x07\x1b[31mfix\x1b[0m the \x08bug"}},
                {"type": "assistant", "message": {"model": "claude-fable-5-2"}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "content": "x" * 150000}]}},
                {"type": "assistant", "message": {"model": "<synthetic>"}},
            ]
            with open(jpath, "w") as f:
                for r in records:
                    f.write(json.dumps(r) + "\n")
            with mock.patch.object(hs, "PROJECTS_DIR", tmp):
                meta = hs.session_metadata(sid, "/tmp/demo")
            self.assertEqual(meta["model"], "claude-fable-5-2")
            self.assertEqual(meta["last_prompt"], "fix the bug")
            self.assertGreater(meta["transcript_bytes"], 150000)

    def test_show_sanitizes_legacy_prompt_escape_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            mpath = os.path.join(tmp, "manifest.json")
            with open(mpath, "w") as f:
                json.dump({
                    "saved_at": "2026-12-16 23:00:00",
                    "workspaces": [{
                        "label": "demo",
                        "focused": False,
                        "tabs": [{
                            "panes": [{
                                "cwd": tmp,
                                "session_id": "11111111-2222-3333-4444-555555555555",
                                "session_name": "Demo",
                                "last_prompt": "\x1b]0;evil\x07\x1b[32mhello\x1b[0m",
                            }]
                        }]
                    }]
                }, f)
            buf = io.StringIO()
            with mock.patch.object(hs, "MANIFEST", mpath), redirect_stdout(buf):
                hs.show(SimpleNamespace(previous=False, json=False))
            out = buf.getvalue()
            self.assertIn("last: hello", out)
            self.assertNotIn("\x1b", out)


class SnapshotTests(unittest.TestCase):
    def test_snapshot_permissions_rec_cwd_and_default_tab_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            mpath = os.path.join(tmp, "claude-sessions.json")
            ppath = os.path.join(tmp, "claude-sessions.prev.json")
            old_cwd = os.path.join(tmp, "parent")
            real_cwd = os.path.join(tmp, "parent", "sub")
            os.makedirs(real_cwd)

            # Seed an old 0644 manifest with a session that drops out -> triggers PREVIOUS rotation
            with open(mpath, "w") as f:
                json.dump({
                    "saved_at": "2026-12-16 22:00:00",
                    "workspaces": [{"label": "w", "tabs": [{"panes": [{"cwd": tmp, "session_id": "old-sid"}]}]}],
                }, f)
            os.chmod(mpath, 0o644)

            sessions = {
                12345: {
                    "pid": 12345,
                    "kind": "interactive",
                    "cwd": real_cwd,
                    "name": "SubSess",
                    "sessionId": "22222222-3333-4444-5555-666666666666",
                }
            }

            def fake_herdr(*args, check=True):
                if args == ("workspace", "list"):
                    return {"workspaces": [{"workspace_id": "w1", "label": "w", "number": 1, "focused": True}]}
                if args == ("tab", "list"):
                    return {"tabs": [
                        {"tab_id": "w1:t2", "workspace_id": "w1", "number": 2, "label": "1"},
                        {"tab_id": "w1:t3", "workspace_id": "w1", "number": 3, "label": "custom-tab"},
                    ]}
                if args == ("pane", "list"):
                    return {"panes": [
                        {"pane_id": "w1:p1", "tab_id": "w1:t2", "cwd": old_cwd, "foreground_cwd": real_cwd, "agent": "claude", "terminal_title_stripped": "SubSess"},
                        {"pane_id": "w1:p2", "tab_id": "w1:t3", "cwd": tmp, "agent": None},
                    ]}
                if args[0] == "pane" and args[1] == "process-info":
                    return {"process_info": {"foreground_processes": []}}
                return {}

            with (
                mock.patch.object(hs, "MANIFEST", mpath),
                mock.patch.object(hs, "PREVIOUS", ppath),
                mock.patch.object(hs, "PROJECTS_DIR", tmp),
                mock.patch.object(hs, "registry", return_value=sessions),
                mock.patch.object(hs, "herdr", side_effect=fake_herdr),
            ):
                hs.snapshot(SimpleNamespace(quiet=True, force=False))

            self.assertEqual(stat.S_IMODE(os.stat(mpath).st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(os.stat(ppath).st_mode), 0o600)
            with open(mpath) as f:
                saved = json.load(f)
            t1, t2 = saved["workspaces"][0]["tabs"]
            self.assertNotIn("label", t1)  # automatic "1" is not frozen as a permanent label
            self.assertEqual(t2["label"], "custom-tab")
            self.assertEqual(t1["panes"][0]["cwd"], real_cwd)


class RestoreTests(unittest.TestCase):
    def test_restore_skips_missing_cwd_claude_session_and_quotes_valid_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest_path = os.path.join(tmp, "manifest.json")
            missing_cwd = os.path.join(tmp, "deleted-repo")
            valid_cwd = os.path.join(tmp, "valid-repo")
            os.makedirs(valid_cwd)
            manifest = {
                "saved_at": "2026-12-16 23:00:00",
                "workspaces": [
                    {
                        "label": "demo",
                        "focused": False,
                        "tabs": [
                            {
                                "panes": [
                                    {
                                        "cwd": missing_cwd,
                                        "session_id": "11111111-2222-3333-4444-555555555555",
                                        "session_name": "Missing",
                                        "args": ["--dangerously-skip-permissions"],
                                    },
                                    {
                                        "cwd": valid_cwd,
                                        "session_id": "22222222-3333-4444-5555-666666666666",
                                        "session_name": "Valid",
                                        "args": ["--model", "claude sonnet"],
                                    },
                                ],
                            }
                        ],
                    }
                ],
            }
            with open(manifest_path, "w") as f:
                json.dump(manifest, f)

            calls = []

            def fake_herdr(*args, check=True):
                calls.append(args)
                if args == ("workspace", "list"):
                    return {"workspaces": [{"workspace_id": "w1", "label": "demo", "number": 1, "focused": False}]}
                if args == ("tab", "list"):
                    return {"tabs": [{"tab_id": "w1:t1", "workspace_id": "w1", "number": 1}]}
                if args == ("pane", "list"):
                    return {"panes": [
                        {"pane_id": "w1:p1", "tab_id": "w1:t1", "cwd": tmp, "agent": None},
                        {"pane_id": "w1:p2", "tab_id": "w1:t1", "cwd": valid_cwd, "agent": None},
                    ]}
                return {}

            with (
                mock.patch.object(hs, "MANIFEST", manifest_path),
                mock.patch.object(hs, "server_running", return_value=True),
                mock.patch.object(hs, "registry", return_value={}),
                mock.patch.object(hs, "herdr", side_effect=fake_herdr),
                mock.patch.object(hs.subprocess, "run", return_value=SimpleNamespace(returncode=0)),
                mock.patch.dict(os.environ, {"HOME": tmp}),
            ):
                hs.restore(SimpleNamespace(dry_run=False, previous=False))

            run_calls = [c for c in calls if c[:2] == ("pane", "run")]
            self.assertEqual(len(run_calls), 1)
            self.assertEqual(run_calls[0][2], "w1:p2")
            self.assertIn("cd " + hs.shell_quote(valid_cwd), run_calls[0][3])
            self.assertIn("'claude sonnet'", run_calls[0][3])

    def test_restore_fresh_workspace_uses_root_idx_cwd_and_renames_first_tab(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest_path = os.path.join(tmp, "manifest.json")
            dir_a = os.path.join(tmp, "a")
            dir_b = os.path.join(tmp, "b")
            os.makedirs(dir_a)
            os.makedirs(dir_b)
            # Saved pane 1 is on the left (x=0 -> root_idx=1), saved pane 0 is on the right (x=50)
            manifest = {
                "saved_at": "2026-12-16 23:00:00",
                "workspaces": [{
                    "label": "fresh",
                    "focused": False,
                    "tabs": [{
                        "label": "my-first-tab",
                        "panes": [
                            {"cwd": dir_a, "rect": {"x": 50, "y": 0, "width": 50, "height": 40}},
                            {"cwd": dir_b, "rect": {"x": 0, "y": 0, "width": 50, "height": 40}},
                        ],
                    }],
                }],
            }
            with open(manifest_path, "w") as f:
                json.dump(manifest, f)

            calls = []
            state = {"workspaces": [], "tabs": [], "panes": []}

            def fake_herdr(*args, check=True):
                calls.append(args)
                if args == ("workspace", "list"):
                    return {"workspaces": list(state["workspaces"])}
                if args == ("tab", "list"):
                    return {"tabs": list(state["tabs"])}
                if args == ("pane", "list"):
                    return {"panes": list(state["panes"])}
                if args[:2] == ("workspace", "create"):
                    state["workspaces"] = [{"workspace_id": "w1", "label": "fresh", "number": 1, "focused": False}]
                    state["tabs"] = [{"tab_id": "w1:t1", "workspace_id": "w1", "number": 1, "label": "1"}]
                    state["panes"] = [{"pane_id": "w1:p1", "tab_id": "w1:t1", "cwd": dir_b, "agent": None}]
                    return {"workspace": state["workspaces"][0]}
                if args[:2] == ("pane", "split"):
                    p2 = {"pane_id": "w1:p2", "tab_id": "w1:t1", "cwd": dir_a, "agent": None}
                    state["panes"].append(p2)
                    return {"pane": p2}
                return {}

            with (
                mock.patch.object(hs, "MANIFEST", manifest_path),
                mock.patch.object(hs, "server_running", return_value=True),
                mock.patch.object(hs, "registry", return_value={}),
                mock.patch.object(hs, "herdr", side_effect=fake_herdr),
            ):
                hs.restore(SimpleNamespace(dry_run=False, previous=False))

            ws_create = [c for c in calls if c[:2] == ("workspace", "create")][0]
            self.assertEqual(ws_create[ws_create.index("--cwd") + 1], dir_b)
            tab_rename = [c for c in calls if c[:2] == ("tab", "rename")]
            self.assertEqual(tab_rename, [("tab", "rename", "w1:t1", "my-first-tab")])

    def test_restore_rerun_2x2_matches_by_rect_and_skips_already_live_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest_path = os.path.join(tmp, "manifest.json")
            os.makedirs(os.path.join(tmp, "p0"))
            os.makedirs(os.path.join(tmp, "p1"))
            os.makedirs(os.path.join(tmp, "p2"))
            os.makedirs(os.path.join(tmp, "p3"))
            sid_live = "aaaaaaaa-1111-1111-1111-111111111111"
            sid_dead = "bbbbbbbb-2222-2222-2222-222222222222"
            manifest = {
                "saved_at": "2026-12-16 23:00:00",
                "workspaces": [{
                    "label": "grid",
                    "focused": False,
                    "tabs": [{
                        "panes": [
                            {"cwd": os.path.join(tmp, "p0"), "rect": {"x": 0, "y": 0, "width": 50, "height": 20}},
                            {"cwd": os.path.join(tmp, "p1"), "rect": {"x": 0, "y": 20, "width": 50, "height": 20}, "session_id": sid_live, "session_name": "Live"},
                            {"cwd": os.path.join(tmp, "p2"), "rect": {"x": 50, "y": 0, "width": 50, "height": 20}, "session_id": sid_dead, "session_name": "Dead"},
                            {"cwd": os.path.join(tmp, "p3"), "rect": {"x": 50, "y": 20, "width": 50, "height": 20}},
                        ],
                    }],
                }],
            }
            with open(manifest_path, "w") as f:
                json.dump(manifest, f)

            # Live Herdr has pane order swapped relative to saved index (p2 is top-right, p3 is bottom-left)
            live_panes = [
                {"pane_id": "w1:p1", "tab_id": "w1:t1", "cwd": os.path.join(tmp, "p0"), "agent": None},
                {"pane_id": "w1:p2", "tab_id": "w1:t1", "cwd": os.path.join(tmp, "p2"), "agent": None},
                {"pane_id": "w1:p3", "tab_id": "w1:t1", "cwd": os.path.join(tmp, "p1"), "agent": "claude"},
                {"pane_id": "w1:p4", "tab_id": "w1:t1", "cwd": os.path.join(tmp, "p3"), "agent": None},
            ]
            live_layout_rects = {
                "panes": [
                    {"pane_id": "w1:p1", "rect": {"x": 0, "y": 0, "width": 50, "height": 20}},
                    {"pane_id": "w1:p2", "rect": {"x": 50, "y": 0, "width": 50, "height": 20}},
                    {"pane_id": "w1:p3", "rect": {"x": 0, "y": 20, "width": 50, "height": 20}},
                    {"pane_id": "w1:p4", "rect": {"x": 50, "y": 20, "width": 50, "height": 20}},
                ]
            }
            sessions = {777: {"pid": 777, "kind": "interactive", "cwd": os.path.join(tmp, "p1"), "sessionId": sid_live}}
            calls = []

            def fake_herdr(*args, check=True):
                calls.append(args)
                if args == ("workspace", "list"):
                    return {"workspaces": [{"workspace_id": "w1", "label": "grid", "number": 1, "focused": False}]}
                if args == ("tab", "list"):
                    return {"tabs": [{"tab_id": "w1:t1", "workspace_id": "w1", "number": 1}]}
                if args == ("pane", "list"):
                    return {"panes": live_panes}
                if args[:2] == ("pane", "layout"):
                    return {"layout": live_layout_rects}
                if args[:2] == ("pane", "process-info"):
                    pid = 777 if args[3] == "w1:p3" else 1
                    return {"process_info": {"foreground_processes": [{"pid": pid, "argv": ["claude"]}]}}
                return {}

            with (
                mock.patch.object(hs, "MANIFEST", manifest_path),
                mock.patch.object(hs, "server_running", return_value=True),
                mock.patch.object(hs, "registry", return_value=sessions),
                mock.patch.object(hs, "herdr", side_effect=fake_herdr),
                mock.patch.object(hs.subprocess, "run", return_value=SimpleNamespace(returncode=0)),
            ):
                hs.restore(SimpleNamespace(dry_run=False, previous=False))

            run_calls = [c for c in calls if c[:2] == ("pane", "run")]
            self.assertEqual(len(run_calls), 1)
            self.assertEqual(run_calls[0][2], "w1:p2")  # top-right pane gets sid_dead, NOT w1:p3!
            self.assertIn(sid_dead, run_calls[0][3])

    def test_match_panes_across_window_resize_and_dry_run_uses_layout(self):
        # 3 equal columns saved at width=60, live at width=120 (and vice versa)
        mpanes = [
            {"cwd": "/tmp/a", "rect": {"x": 0, "y": 0, "width": 20, "height": 40}},
            {"cwd": "/tmp/b", "rect": {"x": 20, "y": 0, "width": 20, "height": 40}},
            {"cwd": "/tmp/c", "rect": {"x": 40, "y": 0, "width": 20, "height": 40}},
        ]
        live_panes = [
            {"pane_id": "w1:p1", "tab_id": "w1:t1", "cwd": "/tmp/a", "agent": None},
            {"pane_id": "w1:p2", "tab_id": "w1:t1", "cwd": "/tmp/c", "agent": None},
            {"pane_id": "w1:p3", "tab_id": "w1:t1", "cwd": "/tmp/b", "agent": None},
        ]
        wide_rects = {
            "w1:p1": {"x": 0, "y": 0, "width": 40, "height": 40},
            "w1:p2": {"x": 80, "y": 0, "width": 40, "height": 40},
            "w1:p3": {"x": 40, "y": 0, "width": 40, "height": 40},
        }
        mapped = hs.match_panes_by_position(mpanes, live_panes, wide_rects)
        self.assertEqual({k: v["pane_id"] for k, v in mapped.items()}, {0: "w1:p1", 1: "w1:p3", 2: "w1:p2"})

        # And shrinking 120 -> 60
        narrow_mpanes = [
            {"cwd": "/tmp/a", "rect": {"x": 0, "y": 0, "width": 40, "height": 40}},
            {"cwd": "/tmp/b", "rect": {"x": 40, "y": 0, "width": 40, "height": 40}},
            {"cwd": "/tmp/c", "rect": {"x": 80, "y": 0, "width": 40, "height": 40}},
        ]
        narrow_rects = {
            "w1:p1": {"x": 0, "y": 0, "width": 20, "height": 40},
            "w1:p2": {"x": 40, "y": 0, "width": 20, "height": 40},
            "w1:p3": {"x": 20, "y": 0, "width": 20, "height": 40},
        }
        mapped_narrow = hs.match_panes_by_position(narrow_mpanes, live_panes, narrow_rects)
        self.assertEqual({k: v["pane_id"] for k, v in mapped_narrow.items()}, {0: "w1:p1", 1: "w1:p3", 2: "w1:p2"})

        # Verify restore --dry-run inspects pane layout and prints the position-matched pane ID
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "b"))
            mpath = os.path.join(tmp, "m.json")
            sid = "cccccccc-3333-3333-3333-333333333333"
            with open(mpath, "w") as f:
                json.dump({
                    "saved_at": "2026-12-17 00:00:00",
                    "workspaces": [{
                        "label": "cols",
                        "focused": False,
                        "tabs": [{
                            "panes": [
                                {"cwd": tmp, "rect": {"x": 0, "y": 0, "width": 20, "height": 40}},
                                {"cwd": os.path.join(tmp, "b"), "rect": {"x": 20, "y": 0, "width": 20, "height": 40}, "session_id": sid, "session_name": "Mid"},
                                {"cwd": tmp, "rect": {"x": 40, "y": 0, "width": 20, "height": 40}},
                            ]
                        }]
                    }]
                }, f)

            def fake_herdr(*args, check=True):
                if args == ("workspace", "list"):
                    return {"workspaces": [{"workspace_id": "w1", "label": "cols", "number": 1, "focused": False}]}
                if args == ("tab", "list"):
                    return {"tabs": [{"tab_id": "w1:t1", "workspace_id": "w1", "number": 1}]}
                if args == ("pane", "list"):
                    return {"panes": live_panes}
                if args[:2] == ("pane", "layout"):
                    return {"layout": {"panes": [{"pane_id": pid, "rect": r} for pid, r in wide_rects.items()]}}
                return {}

            buf = io.StringIO()
            with (
                mock.patch.object(hs, "MANIFEST", mpath),
                mock.patch.object(hs, "server_running", return_value=True),
                mock.patch.object(hs, "registry", return_value={}),
                mock.patch.object(hs, "herdr", side_effect=fake_herdr),
                redirect_stdout(buf),
            ):
                hs.restore(SimpleNamespace(dry_run=True, previous=False))
            self.assertIn("w1:p3: cd ", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
