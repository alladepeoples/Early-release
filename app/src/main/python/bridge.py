"""Runs the MediaForge web app inside the Android app.

The web page and splitter are the original scripts. Android has no separate
python command, so jobs run in a thread here instead of as a child process.
"""
import importlib
import os
import signal
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

_paused = threading.Event()
_stop = threading.Event()
_lock = threading.Lock()
_procs = set()


class JobStopped(BaseException):
    """BaseException so the splitter's own error handling lets it through."""


def _checkpoint():
    while _paused.is_set() and not _stop.is_set():
        time.sleep(0.2)
    if _stop.is_set():
        raise JobStopped()


class _Popen(subprocess.Popen):
    def __init__(self, *args, **kwargs):
        _checkpoint()
        super().__init__(*args, **kwargs)
        with _lock:
            _procs.add(self)


def _run(cmd, capture_output=False, text=False, timeout=None):
    pipe = subprocess.PIPE if capture_output else None
    with _Popen(cmd, stdout=pipe, stderr=pipe, text=text) as p:
        try:
            out, err = p.communicate(timeout=timeout)
        except BaseException:
            p.kill()
            raise
        finally:
            with _lock:
                _procs.discard(p)
    _checkpoint()
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)


class _Subprocess:
    PIPE = subprocess.PIPE
    Popen = _Popen
    run = staticmethod(_run)


def _signal_procs(sig):
    with _lock:
        for p in list(_procs):
            if p.poll() is None:
                p.send_signal(sig)
            else:
                _procs.discard(p)


def _set_busy(busy):
    try:
        from java import jclass
    except ImportError:
        return
    jclass("com.alladepeoples.mediaforge.MediaService").setBusy(busy)


def _load_splitter(env, emit):
    os.environ.update(env)
    sys.modules.pop("audiobook_split", None)
    mod = importlib.import_module("audiobook_split")

    def _print(*args, sep=" ", **_):
        for line in sep.join(str(a) for a in args).split("\n"):
            emit(line.rstrip())

    class _Signal:
        SIGTERM = signal.SIGTERM

        @staticmethod
        def signal(*_):
            pass  # only allowed on the main thread; Stop is handled here

    original_extract = mod.extract_chapter

    def _extract(*args, **kwargs):
        _checkpoint()
        result = original_extract(*args, **kwargs)
        _checkpoint()
        return result

    mod.print = _print
    mod.signal = _Signal
    mod.subprocess = _Subprocess
    mod.extract_chapter = _extract
    return mod


def _job(wm, argv, env):
    emit = wm._job_output.put
    saved_env, saved_argv = dict(os.environ), sys.argv
    result = "__ERROR__"
    try:
        _set_busy(True)
        sys.argv = ["audiobook_split.py"] + argv
        try:
            _load_splitter(env, emit).main()
            result = "__DONE__"
        except SystemExit as e:
            result = "__DONE__" if e.code in (0, None) else "__ERROR__"
        except JobStopped:
            emit("⚠ Stopped by user. Run again to resume where it left off.")
        except BaseException:
            for line in traceback.format_exc().splitlines():
                emit(line)
    finally:
        sys.argv = saved_argv
        os.environ.clear()
        os.environ.update(saved_env)
        _paused.clear()
        _stop.clear()
        with _lock:
            _procs.clear()
        _set_busy(False)
        wm._job_running = False
        emit(result)


def build_app():
    import mediaforge_web as wm
    from flask import jsonify, request

    def run_tool(tool):
        if tool != "audiobook":
            return jsonify(ok=False, error="Only the audiobook splitter is in the app so far.")
        if wm._job_running:
            return jsonify(ok=False, error="A job is already running.")
        s = request.get_json() or {}
        env = {k: v for k, v in wm._env_audiobook(s).items() if v != ""}
        env.update({k: str(v) for k, v in s.items() if k.isupper() and str(v) != ""})
        files = s.get("queue_files")
        if isinstance(files, list) and files:
            qpath = Path.home() / "mf_queue_audiobook.txt"
            qpath.write_text("\n".join(x for x in files if isinstance(x, str)) + "\n", encoding="utf-8")
            env["ABSPLIT_FILE_LIST"] = str(qpath)
        argv = ["--interval", str(s.get("interval") or "30")]
        if str(s.get("max_chapter", "")) != "":
            argv += ["--max-chapter", str(s["max_chapter"])]
        for key, flag in (("dry_run", "--dry-run"), ("verbose", "--verbose"),
                          ("reset_resume", "--reset-resume")):
            if s.get(key) == "1":
                argv.append(flag)
        while not wm._job_output.empty():
            wm._job_output.get_nowait()
        _paused.clear()
        _stop.clear()
        wm._job_running = True
        threading.Thread(target=_job, args=(wm, argv, env), daemon=True).start()
        return jsonify(ok=True)

    def control(action):
        def view():
            if not wm._job_running:
                return jsonify(ok=False, error="No running job.")
            if action == "pause":
                _paused.set()
                _signal_procs(signal.SIGSTOP)
            elif action == "resume":
                _paused.clear()
                _signal_procs(signal.SIGCONT)
            else:
                _stop.set()
                _paused.clear()
                _signal_procs(signal.SIGKILL)
            return jsonify(ok=True)
        return view

    wm.app.view_functions["run_tool"] = run_tool
    for action in ("pause", "resume", "stop"):
        wm.app.view_functions["job_" + action] = control(action)

    @wm.app.after_request
    def only_audiobook(response):
        if request.path == "/" and response.mimetype == "text/html":
            css = "<style>.tool-card:not(#card-audiobook){display:none!important}</style>"
            response.set_data(response.get_data(as_text=True).replace("</head>", css + "</head>", 1))
        return response

    return wm.app


def setup(native_dir, home):
    """Point 'ffmpeg' and 'ffprobe' at the binaries bundled in the APK."""
    os.environ["HOME"] = home
    bindir = Path(home) / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    for name in ("ffmpeg", "ffprobe"):
        link = bindir / name
        if link.is_symlink() or link.exists():
            link.unlink()  # the install path changes on every update
        link.symlink_to(Path(native_dir) / f"lib{name}.so")
    os.environ["PATH"] = f"{bindir}:{os.environ.get('PATH', '')}"
    # the settings screen checks that this file exists
    (Path(home) / "audiobook_split.py").write_text("# settings marker\n")
    sys.path[:] = [p for p in sys.path if p not in ("", home)]
    tmp = Path(home) / "tmp"
    tmp.mkdir(exist_ok=True)
    os.environ["TMPDIR"] = str(tmp)


def serve(native_dir, home, port):
    setup(native_dir, home)
    build_app().run(host="127.0.0.1", port=port, debug=False, threaded=True)
