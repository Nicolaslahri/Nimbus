"""The widget host: what the bar talks to. Lists the gallery, adds and removes widgets, serves resolved models and
runs widget actions. Deleting anything (a widget, a task) needs `confirmed=True`: the bar asks the user first."""
from __future__ import annotations

import time

from . import adapters, providers, spec
from .gallery import BY_ID, GALLERY
from .store import Store


class Host:
    def __init__(self, store: Store | None = None, ctx: providers.Ctx | None = None) -> None:
        self.store = store or Store()
        self.ctx = ctx or providers.Ctx(self.store)
        self.ctx.store = self.store
        self._state: dict[str, dict] = {}
        self._cache: dict[str, tuple[float, object, dict]] = {}   # slow widgets (weather, calendar...) honour refresh_s

    # ---- catalog
    def supported(self, s: dict) -> bool:
        return adapters.OS in s["platforms"]

    def catalog(self) -> list[dict]:
        return [{"id": s["id"], "name": s["name"], "description": s["description"], "icon": s["icon"],
                 "accent": s["accent"], "category": s["category"], "size": s["size"], "params": s["params"],
                 "available": self.supported(s)} for s in GALLERY]

    # ---- instances
    def _instance(self, uid: str) -> dict | None:
        return next((i for i in self.store.instances() if i["uid"] == uid), None)

    def add(self, type_: str, params: dict | None = None) -> dict:
        s = BY_ID.get(type_)
        if not s:
            return {"ok": False, "error": f"No widget called {type_}"}
        if not self.supported(s):
            return {"ok": False, "error": f"{s['name']} is not available on this system"}
        inst = self.store.add_instance(type_, spec.coerce_params(s, params))
        return {"ok": True, "uid": inst["uid"]}

    def set_params(self, uid: str, params: dict) -> dict:
        inst = self._instance(uid)
        if not inst:
            return {"ok": False, "error": "That widget is gone"}
        self._cache.pop(uid, None)
        merged = {**inst["params"], **(params or {})}
        self.store.update_instance(uid, spec.coerce_params(BY_ID[inst["type"]], merged))
        return {"ok": True}

    def remove(self, uid: str, confirmed: bool = False) -> dict:
        inst = self._instance(uid)
        if not inst:
            return {"ok": False, "error": "That widget is gone"}
        if not confirmed:
            return {"ok": False, "needs_confirm": True,
                    "message": f"Remove the {BY_ID[inst['type']]['name']} widget? Its settings go with it."}
        self.store.remove_instance(uid)
        self._state.pop(uid, None)
        self._cache.pop(uid, None)
        return {"ok": True}

    def _ctx(self, uid: str) -> providers.Ctx:
        return providers.Ctx(self.store, self.ctx.now, self._state.setdefault(uid, {}))

    def model(self, uid: str) -> dict | None:
        """Fresh resolved model for one added widget (never raises: a broken provider becomes an error line)."""
        inst = self._instance(uid)
        if not inst or inst["type"] not in BY_ID:
            return None
        s = BY_ID[inst["type"]]
        hit = self._cache.get(uid)
        if hit and s["refresh_s"] >= 30 and time.monotonic() - hit[0] < s["refresh_s"] and hit[1] == self.ctx.now().date():
            return hit[2]
        params = spec.coerce_params(s, inst["params"])
        try:
            data = providers.PROVIDERS[s["provider"]](self._ctx(uid), params)
        except Exception as e:  # noqa: BLE001
            data = {"error": f"{s['name']} failed: {e}"}
        m = spec.render_model(s, data)
        m.update(uid=uid, params=s["params"], params_now=params, refresh_s=s["refresh_s"], size=s["size"],
                 actions=[{"id": a["id"], "label": a["label"], "input": a.get("input", ""), "confirm": bool(a.get("confirm"))}
                          for a in s["actions"]], at=time.time())
        self._cache[uid] = (time.monotonic(), self.ctx.now().date(), m)
        return m

    def models(self) -> list[dict]:
        return [m for m in (self.model(i["uid"]) for i in self.store.instances()) if m]

    # ---- actions
    def act(self, uid: str, action: str, args: dict | None = None, confirmed: bool = False) -> dict:
        inst = self._instance(uid)
        if not inst or inst["type"] not in BY_ID:
            return {"ok": False, "error": "That widget is gone"}
        s = BY_ID[inst["type"]]
        a = next((x for x in s["actions"] if x["id"] == action), None)
        fn = providers.ACTIONS.get(s["provider"], {}).get(action)
        if not a or not fn:
            return {"ok": False, "error": "Unknown action"}
        if a.get("confirm") and not confirmed:
            return {"ok": False, "needs_confirm": True, "message": f"{a['label']}? This cannot be undone."}
        args = dict(args or {})
        args.setdefault("action", action)
        self._cache.pop(uid, None)
        try:
            return fn(self._ctx(uid), spec.coerce_params(s, inst["params"]), args)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}
