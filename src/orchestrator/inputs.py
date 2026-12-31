"""Input validation and multimodal message construction for Stage 1."""

import base64
import mimetypes
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import JsonValue

from src.orchestrator.schemas import BugReportInput

SUPPORTED_IMAGE_MIMES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})


def _image_mime_type(image_path: str) -> str:
    """Return a screenshot's MIME type, or raise when the file is missing or not a supported image."""
    path = Path(image_path)
    if not path.is_file():
        raise FileNotFoundError(f"Screenshot not found: {image_path}")
    mime_type, _ = mimetypes.guess_type(path.name)
    if mime_type is None or mime_type not in SUPPORTED_IMAGE_MIMES:
        raise ValueError(
            f"Unsupported image format for {path.name!r}; expected PNG, JPEG, GIF, or WEBP."
        )
    return mime_type


def validate_report_input(report: BugReportInput) -> None:
    """Validate bug report text and optional screenshot before calling the model."""
    if not report.text or not report.text.strip():
        raise ValueError("Bug report text must not be empty.")
    if report.image_path:
        _image_mime_type(report.image_path)


def encode_image_block(image_path: str) -> dict[str, JsonValue]:
    """Check an image file, read it, and return a base64 image_url content block."""
    mime_type = _image_mime_type(image_path)
    encoded = base64.b64encode(Path(image_path).read_bytes()).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{encoded}"}}


def build_stage1_messages(system_prompt: str, report: BugReportInput) -> list[SystemMessage | HumanMessage]:
    """Validate inputs and build system + multimodal user messages for Stage 1."""
    validate_report_input(report)
    content: str | list[str | dict[str, JsonValue]] = report.text
    if report.image_path:
        content = [{"type": "text", "text": report.text}, encode_image_block(report.image_path)]
    return [SystemMessage(content=system_prompt), HumanMessage(content=content)]
