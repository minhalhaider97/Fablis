from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


def problem(status: int, code: str, message: str):
    raise HTTPException(status, {"code": code, "message": message})


async def http_error(request: Request, error: HTTPException):
    detail = (
        error.detail
        if isinstance(error.detail, dict)
        else {
            "code": "request_failed",
            "message": str(error.detail),
        }
    )
    return JSONResponse(
        {
            "type": "about:blank",
            "title": detail["message"],
            "status": error.status_code,
            "code": detail["code"],
            "detail": detail["message"],
            "instance": request.url.path,
        },
        status_code=error.status_code,
        media_type="application/problem+json",
        headers=error.headers,
    )


async def validation_error(request: Request, error: RequestValidationError):
    return JSONResponse(
        {
            "type": "about:blank",
            "title": "Validation failed",
            "status": 422,
            "code": "validation_failed",
            "detail": "Check the highlighted fields.",
            "errors": [
                {"field": ".".join(map(str, e["loc"][1:])), "message": e["msg"]}
                for e in error.errors()
            ],
        },
        status_code=422,
        media_type="application/problem+json",
    )
