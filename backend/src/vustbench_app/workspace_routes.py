"""Territory import and read-only views of prepared workspaces."""

from contextlib import asynccontextmanager
from pathlib import Path
import tempfile
from threading import RLock

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from .runs import RunBusyError, RunManager
from .workspaces import MAX_UPLOAD_BYTES, Workspaces, unpack_territory, workspace_result


@asynccontextmanager
async def uploaded_file(request: Request):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(delete=False) as stream:
            temporary = Path(stream.name)
            size = 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(413, "Размер файла превышает 512 МБ.")
                stream.write(chunk)
        if not size:
            raise HTTPException(422, "Загружен пустой файл.")
        yield temporary
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def attach_workspace_routes(app: FastAPI, workspaces: Workspaces, manager: RunManager, create_model) -> None:
    model_lock = RLock()
    cached_id = None
    cached_model = None

    def state(identifier):
        try:
            workspaces.reap()
            item = workspaces.read(identifier)
            if item["kind"] != "territory":
                raise FileNotFoundError(identifier)
            return item
        except FileNotFoundError as error:
            raise HTTPException(404, "Рабочий набор не найден.") from error
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    def source(identifier):
        item = state(identifier)
        if item["status"] != "completed":
            raise HTTPException(409, "Расчёт рабочего набора ещё не готов.")
        return workspaces.sources(identifier)

    def model(identifier):
        nonlocal cached_id, cached_model
        settings = source(identifier)
        with model_lock:
            if identifier != cached_id:
                cached_model = create_model(settings)
                cached_id = identifier
            return cached_model

    def start(identifier):
        try:
            with manager._lock:
                manager.reap()
                if manager.processes:
                    raise RunBusyError("Дождитесь завершения другого расчёта.")
                return workspaces.start(identifier)
        except RunBusyError as error:
            raise HTTPException(409, str(error)) from error
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    def read_result(identifier):
        source(identifier)
        root = workspaces.directory(identifier)
        path = root / "result.json"
        return path, None if path.is_file() else workspace_result(root, model(identifier).state)

    @app.post("/api/workspaces/territory", status_code=202, tags=["workspaces"])
    async def create_territory_workspace(request: Request, name: str = Query(min_length=1, max_length=100)):
        async with uploaded_file(request) as upload:
            item = await run_in_threadpool(workspaces.create, name.strip() or "Загруженная территория")
            try:
                await run_in_threadpool(unpack_territory, upload, workspaces.directory(item["id"]))
            except ValueError as error:
                raise HTTPException(422, str(error)) from error
        return await run_in_threadpool(start, item["id"])

    @app.get("/api/workspaces/{identifier}", tags=["workspaces"])
    def get_workspace(identifier: str):
        return state(identifier)

    @app.get("/api/workspaces/{identifier}/result", tags=["workspaces"])
    def get_result(identifier: str, download: bool = False):
        path, result = read_result(identifier)
        filename = f"vustbench-{identifier}.json" if download else None
        if result is None:
            return FileResponse(path, media_type="application/json", filename=filename)
        headers = {"Content-Disposition": f'attachment; filename="{filename}"'} if filename else None
        return JSONResponse(result, headers=headers)

    async def workspace_view(scope, receive, send):
        route = scope["path"].split("/api/workspace-view/", 1)[-1]
        identifier, _, path = route.partition("/")
        read_endpoints = {"city", "indicators", "criteria", "layers"}
        if scope["method"] != "GET" or path.partition("/")[0] not in read_endpoints:
            await JSONResponse({"detail": "Страница рабочего набора не найдена."}, status_code=404)(scope, receive, send)
            return
        try:
            selected = await run_in_threadpool(model, identifier)
        except HTTPException as error:
            await JSONResponse({"detail": error.detail}, status_code=error.status_code)(scope, receive, send)
            return
        routed = {**scope, "root_path": "", "path": f"/api/{path}", "raw_path": None}
        await selected(routed, receive, send)

    app.mount("/api/workspace-view", workspace_view)
