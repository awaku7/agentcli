# tools/excel_ops_tool.py
from __future__ import annotations

import json
import os
from io import BytesIO
from typing import Any

from .i18n_helper import make_tool_translator
from .response_util import make_std_response

try:
    import msoffcrypto
except ImportError:
    from .._pip_auto import install_with_status as _install_mso

    if not _install_mso("msoffcrypto-tool", "msoffcrypto"):
        msoffcrypto = None  # type: ignore[assignment]

_ = make_tool_translator(__file__)

BUSY_LABEL = True

TOOL_SPEC: dict[str, Any] = {
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "type": "function",
    "function": {
        "name": "excel_ops",
        "description": _(
            "tool.description",
            default="Read/write an Excel (. xlsx) file and get sheet names.",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "excel_ops",
                "excel ops",
                "xlsx",
                "spreadsheet",
                "sheet names",
                "excel file",
            ],
        ),
        "x_search_terms_en": [
            "excel_ops",
            "excel ops",
            "xlsx",
            "spreadsheet",
            "sheet names",
            "excel file",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["read", "write", "get_sheet_names", "keep_only_sheets"],
                    "description": _(
                        "param.action.description",
                        default="Operation.",
                    ),
                },
                "file_path": {
                    "type": "string",
                    "description": _(
                        "param.file_path.description",
                        default="Excel path (absolute).",
                    ),
                },
                "password": {
                    "type": "string",
                    "description": _(
                        "param.password.description",
                        default="Password (prompts if needed).",
                    ),
                },
                "sheet_name": {
                    "type": "string",
                    "description": _(
                        "param.sheet_name.description",
                        default=(
                            "Target sheet name (for read/write). If omitted, read uses the first sheet and write uses 'Sheet1'."
                        ),
                    ),
                },
                "data": {
                    "type": "string",
                    "description": _(
                        "param.data.description",
                        default="Data (JSON string).",
                    ),
                },
                "keep_sheets": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": _(
                        "param.keep_sheets.description",
                        default="Sheets to keep.",
                    ),
                },
                "output_path": {
                    "type": "string",
                    "description": _(
                        "param.output_path.description",
                        default="Output path.",
                    ),
                },
            },
            "required": ["action", "file_path"],
        },
    },
}


def _backup_path(path: str) -> str:
    base = path + ".org"
    if not os.path.exists(base):
        return base
    i = 1
    while True:
        cand = f"{path}.org{i}"
        if not os.path.exists(cand):
            return cand
        i += 1


def _backup_file_if_exists(path: str) -> str | None:
    if not os.path.exists(path):
        return None
    backup = _backup_path(path)
    with open(path, "rb") as fsrc, open(backup, "wb") as fdst:
        fdst.write(fsrc.read())
    return backup


def _prompt_for_password(path: str) -> str | None:
    try:
        from .human_ask_tool import run_tool as human_ask
    except Exception:
        return None

    message = _(
        "prompt.password",
        default="Enter the password for this file:\n{path}",
    ).format(path=path)
    try:
        res_json = human_ask({"message": message, "is_password": True})
        res = json.loads(res_json)
        if isinstance(res, dict) and isinstance(res.get("d"), dict):
            # Standard envelope: the reply lives in d.
            res = res["d"]
    except Exception:
        return None

    pwd = str(res.get("user_reply") or "").strip()
    return pwd or None


def _load_workbook_with_password(
    file_path: str, password: str | None = None, *, data_only: bool = False
):
    try:
        import openpyxl
    except ImportError:
        from .._pip_auto import install_with_status as _install_xl

        _install_xl("openpyxl")
        import openpyxl

    if msoffcrypto is not None:
        with open(file_path, "rb") as fin:
            office = msoffcrypto.OfficeFile(fin)
            encrypted = False
            try:
                encrypted = bool(office.is_encrypted())
            except Exception:
                encrypted = False

            if encrypted:
                if not password:
                    password = _prompt_for_password(file_path)
                if not password:
                    raise RuntimeError(
                        "password is required for encrypted workbook files"
                    )

                office.load_key(password=password)
                decrypted = BytesIO()
                office.decrypt(decrypted)
                decrypted.seek(0)
                return openpyxl.load_workbook(decrypted, data_only=data_only)

    return openpyxl.load_workbook(file_path, data_only=data_only)


def _run_tool_impl(args: dict[str, Any]) -> str:
    action = args.get("action")
    file_path = str(args.get("file_path", "") or "").strip()
    sheet_name = args.get("sheet_name")
    data_str = args.get("data")
    password = str(args.get("password") or "").strip() or None

    if action not in ("read", "write", "get_sheet_names", "keep_only_sheets"):
        raise ValueError("Invalid action")

    if not file_path:
        raise ValueError("file_path is required")

    try:
        # Lazy import openpyxl to keep tool import light.
        import openpyxl
    except ImportError:
        from .._pip_auto import install_with_status as _install_xl

        _install_xl("openpyxl")
        import openpyxl

    if action == "get_sheet_names":
        wb = _load_workbook_with_password(file_path, password=password)
        try:
            return json.dumps(wb.sheetnames, ensure_ascii=False)
        finally:
            wb.close()

    if action == "read":
        wb = _load_workbook_with_password(file_path, password=password, data_only=True)
        try:
            target = sheet_name or wb.sheetnames[0]
            ws = wb[target]
            # Return as list of rows (list of values)
            rows: list[list[Any]] = []
            for row in ws.iter_rows(values_only=True):
                rows.append(list(row))
            return json.dumps(rows, ensure_ascii=False)
        finally:
            wb.close()

    if action == "keep_only_sheets":
        keep_sheets = args.get("keep_sheets")
        output_path = str(args.get("output_path", "") or "").strip()

        if (
            not isinstance(keep_sheets, list)
            or not keep_sheets
            or not all(isinstance(s, str) and s.strip() for s in keep_sheets)
        ):
            raise ValueError(
                "keep_sheets (non-empty array of sheet names) is required for keep_only_sheets"
            )

        keep_sheets = [str(s).strip() for s in keep_sheets]

        if not output_path:
            raise ValueError("output_path is required for keep_only_sheets")

        # Overwrite allowed; create backup if exists.
        backup = _backup_file_if_exists(output_path)

        # Read values from a recalculated file (call recalc_excel before this tool if needed).
        wb_src = _load_workbook_with_password(
            file_path, password=password, data_only=True
        )
        try:
            missing = [s for s in keep_sheets if s not in wb_src.sheetnames]
            if missing:
                raise ValueError(f"keep_sheets contains non-existent sheets: {missing}")

            wb_out = openpyxl.Workbook()
            try:
                # Remove default sheet
                if wb_out.sheetnames:
                    wb_out.remove(wb_out[wb_out.sheetnames[0]])

                for sname in keep_sheets:
                    ws_src = wb_src[sname]
                    ws_out = wb_out.create_sheet(title=sname)

                    # Best-effort layout copy
                    try:
                        ws_out.sheet_format = ws_src.sheet_format
                    except Exception:
                        pass

                    # Row heights
                    try:
                        for r, dim in ws_src.row_dimensions.items():
                            if dim and dim.height is not None:
                                ws_out.row_dimensions[r].height = dim.height
                    except Exception:
                        pass

                    # Column widths
                    try:
                        for col, dim in ws_src.column_dimensions.items():
                            if dim and dim.width is not None:
                                ws_out.column_dimensions[col].width = dim.width
                    except Exception:
                        pass

                    # Values
                    for row in ws_src.iter_rows(values_only=True):
                        ws_out.append(list(row))

                    # Merged cells (ranges only)
                    try:
                        for rng in list(ws_src.merged_cells.ranges):
                            ws_out.merge_cells(str(rng))
                    except Exception:
                        pass

                os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
                wb_out.save(output_path)
            finally:
                wb_out.close()

            try:
                from ..runtime.artifact_helpers import register_artifacts

                artifacts = register_artifacts(
                    [output_path],
                    metadata={
                        "kind": "excel_keep_only_sheets",
                        "kept_sheets": keep_sheets,
                    },
                )
            except Exception:
                artifacts = []
            return json.dumps(
                {
                    "ok": True,
                    "file_path": file_path,
                    "output_path": output_path,
                    "artifacts": artifacts,
                    "backup": backup,
                    "kept_sheets": keep_sheets,
                    "note": "Values-only copy. Call recalc_excel before this tool if you need updated formula results.",
                },
                ensure_ascii=False,
            )
        finally:
            wb_src.close()

    # write
    if os.path.exists(file_path):
        _backup_file_if_exists(file_path)

    if os.path.exists(file_path):
        wb = _load_workbook_with_password(file_path, password=password)
    else:
        wb = openpyxl.Workbook()

    try:
        target = sheet_name or "Sheet1"
        if target in wb.sheetnames:
            ws = wb[target]
            # clear
            ws.delete_rows(1, ws.max_row)
        else:
            ws = wb.create_sheet(title=target)

        if data_str is None:
            data_str = "[]"
        data = json.loads(str(data_str))

        if isinstance(data, list) and data and isinstance(data[0], dict):
            # write header
            keys = list(data[0].keys())
            ws.append(keys)
            for obj in data:
                ws.append([obj.get(k) for k in keys])
        elif isinstance(data, list):
            for row in data:
                if isinstance(row, list):
                    ws.append(row)
                else:
                    ws.append([row])
        else:
            ws.append([data])

        os.makedirs(os.path.dirname(file_path) or ".", exist_ok=True)
        wb.save(file_path)
        try:
            from ..runtime.artifact_helpers import register_artifacts

            artifacts = register_artifacts(
                [file_path],
                metadata={"kind": "excel_write", "sheet": target},
            )
        except Exception:
            artifacts = []
        return json.dumps(
            {
                "ok": True,
                "operation": "write",
                "file_path": file_path,
                "artifacts": artifacts,
                "sheet": target,
            },
            ensure_ascii=False,
        )
    finally:
        wb.close()


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: convert the implementation's payload to the envelope."""
    raw = _run_tool_impl(args)
    payload = json.loads(raw)
    if isinstance(payload, list):
        # "read" returns the sheet rows and "get_sheet_names" returns the
        # sheet names, both as a bare JSON array rather than an object.
        action = str(args.get("action") or "")
        if action == "get_sheet_names":
            data: dict[str, Any] = {"sheet_names": payload}
        elif action == "read":
            data = {"rows": payload}
        else:
            data = {"items": payload}
        return make_std_response(True, "ok", data)
    if "ok" in payload and "msg" in payload:
        # Already an envelope (an early validation return).
        return raw
    message = payload.get("message")
    data = {
        key: value
        for key, value in payload.items()
        if key not in ("ok", "error")
        and not (key == "message" and isinstance(message, str))
    }
    if payload.get("ok", True):
        summary = message if isinstance(message, str) and message else "ok"
        return make_std_response(True, summary, data)
    error = payload.get("error")
    code = ""
    if isinstance(error, dict):
        summary = str(error.get("message") or "")
        code = str(error.get("code") or "")
        data["error"] = error
    elif error is not None:
        summary = message if isinstance(message, str) and message else str(error)
    else:
        summary = message if isinstance(message, str) else ""
    status = None
    if code == "invalid_argument":
        status = "invalid_args"
    elif code == "timeout":
        status = "timeout"
    return make_std_response(False, summary or "error", data, status=status)
