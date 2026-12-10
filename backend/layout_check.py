import asyncio
import json
import logging
import shutil
from pathlib import Path

UPLOAD_DIR = Path(__file__).resolve().parents[1] / '.runtime' / 'uploads'
logger = logging.getLogger(__name__)

class LayoutValidationError(ValueError):
    def __init__(self, candidate, errors):
        self.candidate, self.errors = candidate, errors
        super().__init__('；'.join(errors))


class SoftValidationError(LayoutValidationError):
    """A visual or semantic quality finding that must not override safe HTML checks."""


class VisualCheckUnavailable(RuntimeError):
    """The optional browser measurement could not run in the current environment."""



async def check_layout(source, candidate, width, scope_selector=None):
    node = shutil.which('node')
    if not node:
        raise VisualCheckUnavailable('Node.js 不可用')
    try:
        process = await asyncio.create_subprocess_exec(
            node, str(Path(__file__).with_name('layout_measure.mjs')),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        raise VisualCheckUnavailable(type(exc).__name__) from exc
    try:
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(json.dumps(
                {'source':source,'candidate':candidate,'width':width,
                 'scopeSelector':scope_selector or '', 'uploadDir':str(UPLOAD_DIR)}).encode()), timeout=30)
        except (asyncio.TimeoutError, OSError) as exc:
            raise VisualCheckUnavailable(type(exc).__name__) from exc
        if process.returncode:
            raise VisualCheckUnavailable('Chromium 测量进程不可用')
        try:
            return json.loads(stdout)
        except (TypeError, ValueError) as exc:
            raise VisualCheckUnavailable('浏览器测量没有返回有效结果') from exc
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def check_responsive_layout(candidate, widths):
    """Validate one candidate at every requested viewport and retain width context."""
    normalized = sorted({int(width) for width in widths if int(width) > 0})
    reports = []
    errors = []
    warnings = []
    for width in normalized:
        try:
            report = await check_layout(candidate, candidate, width)
            reports.append(report)
            errors.extend(f'[{width}px] {error}' for error in report.get('errors', []))
            warnings.extend(f'[{width}px] {warning}' for warning in report.get('warnings', []))
        except VisualCheckUnavailable as exc:
            warning = f'浏览器视觉复核暂不可用（{exc}），已继续执行 HTML 结构与内容校验。'
            warnings.append(f'[{width}px] {warning}')
            logger.warning('Responsive visual check skipped at %spx: %s', width, exc)
    if errors:
        raise SoftValidationError(candidate, errors)
    if warnings:
        reports.append({'valid': True, 'errors': [], 'warnings': warnings,
                        'visual_check_available': False})
    return reports
