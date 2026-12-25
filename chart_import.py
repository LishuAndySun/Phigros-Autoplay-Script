import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from convert_ds_at_to_rpe import local_source
from convert_pec_to_org import convert as convert_pec
from convert_rpe150_to_org import convert_file as convert_rpe150_file
from convert_rpe_to_org import NonlinearEvent, convert_file as convert_rpe_file, require, require_resident_directory


def convert_chart_file(source: Path, output: Path):
    """Convert a resident PEC or RPE chart into the standard ORG JSON format.

    RPE 150 uses approximations. RPE 160 tries strict conversion first and
    retries with approximations only for nonlinear events.
    """
    source = source.absolute()
    output = output.absolute()
    require('..' not in output.parts and not output.name.endswith('.icloud'), str(output), 'invalid output path')
    require_resident_directory(output.parent)
    if os.path.lexists(output):
        raise FileExistsError(output)
    text = local_source(source).decode('utf-8-sig')
    if text.lstrip().startswith(('{', '[')):
        if _rpe_version(text) == 150:
            return convert_rpe150_file(source, output)
        try:
            return convert_rpe_file(source, output)
        except NonlinearEvent:
            return convert_rpe150_file(source, output, expected_version=160)
    chart, notices = convert_pec(text)
    payload = json.dumps(chart, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    with TemporaryDirectory(dir=output.parent) as directory:
        staged = Path(directory) / output.name
        staged.write_text(payload + '\n', encoding='utf-8')
        os.link(staged, output)
    return notices


def _rpe_version(text: str):
    """Return ``META.RPEVersion`` when the payload parses as a JSON object, else ``None``."""
    try:
        payload = json.loads(text)
    except ValueError:
        return None
    if isinstance(payload, dict) and isinstance(payload.get('META'), dict):
        return payload['META'].get('RPEVersion')
    return None
