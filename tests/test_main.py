import sys
from types import SimpleNamespace

import main


def test_windowed_web_mode_starts_without_stdout(monkeypatch):
    calls = []
    fake_uvicorn = SimpleNamespace(
        run=lambda *args, **kwargs: calls.append((args, kwargs))
    )
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.setattr(sys, "argv", ["main.py", "--web"])
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(
        main,
        "get_settings",
        lambda: SimpleNamespace(web_host="127.0.0.1", web_port=8000),
    )

    main.main()

    assert sys.stdout is not None
    assert sys.stderr is not None
    assert calls == [
        (
            ("web.app:app",),
            {
                "host": "127.0.0.1",
                "port": 8000,
                "reload": False,
            },
        )
    ]
