# SPDX-License-Identifier: GPL-3.0-or-later
"""The build plate against the REAL engine: the names the add-on offers are the engine's, and the default one gives the
owner's printers the textured plate's bed temperature and Z trim."""
import zipfile

import pytest
from real_helpers import cube, drive
from test_real_export import library, presets  # noqa: F401 - library is a fixture
from slicewright.core import bed_type
from slicewright.engine import jobs

pytestmark = pytest.mark.real_engine


def test_the_plates_offered_are_the_engines(real_sc):
    engine = [choice["value"] for choice in real_sc.config_schema()[bed_type.KEY]["enum"]]
    assert sorted(value for _, value, _ in bed_type.PLATES) == sorted(engine)


@pytest.mark.parametrize("printer", ["Bambu Lab A1 mini 0.4 nozzle", "Bambu Lab P2S 0.4 nozzle"])
def test_the_default_plate_heats_the_bed_for_textured_pei(real_sc, library, tmp_path, printer):
    machine, process, filaments, (cx, cy) = presets(library, printer)
    runner = jobs.JobRunner(real_sc)
    project = {bed_type.KEY: bed_type.engine_value(bed_type.DEFAULT)}
    runner.start(jobs.SliceRequest(machine, process, filaments, [cube("cube", cx=cx, cy=cy, size=10.0)],
                                   project=project))
    final = drive(runner, timeout=120)[-1]
    assert final.state == jobs.DONE, final
    path = tmp_path / "cube.gcode"
    final.result.write_gcode(str(path))
    text = path.read_text()
    assert "; curr_bed_type = Textured PEI Plate" in text
    wanted = filaments[0]["textured_plate_temp_initial_layer"]
    wanted = wanted[0] if isinstance(wanted, list) else wanted
    heating = [line.split(";")[0].strip() for line in text.splitlines() if line.strip().startswith(("M140 S", "M190 S"))]
    assert heating[0] == f"M140 S{wanted}", heating[:4]


def test_the_filaments_id_reaches_the_gcode_and_the_3mf(real_sc, library, tmp_path):
    """The printer reads it to know what is loaded (it was empty: compose_config takes no id from a preset)."""
    machine, process, filaments, (cx, cy) = presets(library, "Bambu Lab P2S 0.4 nozzle")
    index, resolver = library
    entry = next(e for e in index.of_kind("filament") if e.name == "Bambu PLA Basic @BBL P2S")
    resolved = resolver.resolve("filament", entry.id)
    assert resolved.filament_id == "GFA00"
    runner = jobs.JobRunner(real_sc)
    runner.start(jobs.SliceRequest(machine, process, [{**resolved.config, "name": entry.name}],
                                   [cube("cube", cx=cx, cy=cy, size=10.0)],
                                   project={"filament_ids": [resolved.filament_id]}))
    final = drive(runner, timeout=120)[-1]
    assert final.state == jobs.DONE, final
    path = tmp_path / "cube.gcode.3mf"
    final.result.write_gcode_3mf(str(path), {"plate_name": "cube"})
    with zipfile.ZipFile(path) as z:
        assert "; filament_ids = GFA00" in z.read("Metadata/plate_1.gcode").decode()
        assert 'tray_info_idx="GFA00"' in z.read("Metadata/slice_info.config").decode()
