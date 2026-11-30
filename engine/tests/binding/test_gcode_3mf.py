# SPDX-License-Identifier: AGPL-3.0-only
"""M5 layer 10: write_gcode_3mf with the PlateData port (02 section 5.9, engine/src/glue/plate_glue.cpp).

The file is opened with Orca's own reader (load_bbs_3mf, through the private _load_3mf_summary hook) and the fields
the Bambu firmware reads are compared with the slice."""
import hashlib
import re
import zipfile

import numpy as np
import pytest

sc = pytest.importorskip("slicewright_engine")
import bbl_profiles  # noqa: E402
import cube_case  # noqa: E402
from test_thumbnails import decode_png, image  # noqa: E402
from test_validating_errors import box  # noqa: E402

NATIVE = sc._native


def a1(thumbnails=None, name="Plate A"):
    printer = bbl_profiles.resolve("machine", "Bambu Lab A1 0.4 nozzle")
    process = bbl_profiles.resolve("process", "0.20mm Standard @BBL A1")
    filament = bbl_profiles.resolve("filament", "Bambu PLA Basic @BBL A1")
    flat = sc.normalize_config(sc.compose_config({**printer, "thumbnails": "16x16/PNG"}, process, [filament]))["config"]
    j = sc.SliceJob()
    j.set_config(flat)
    j.add_object("cube", *box(128.0, 128.0))
    if thumbnails is not None:
        j.set_thumbnails(thumbnails)
    return j.run()


def config_xml(z, name):
    return z.read(name).decode()


def meta(xml, key):
    m = re.search(rf'<metadata key="{key}" value="([^"]*)"', xml)
    return m.group(1) if m else None


@pytest.fixture(scope="module")
def a1_file(tmp_path_factory):
    big = image(64, 64, 7)
    r = a1([image(16, 16), big])
    path = tmp_path_factory.mktemp("3mf") / "plate.gcode.3mf"
    r.write_gcode_3mf(str(path), {"plate_name": "Plate A", "ignored": 1})
    return r, path, big


def test_the_archive_has_the_parts_the_firmware_reads(a1_file):
    _, path, _ = a1_file
    names = set(zipfile.ZipFile(path).namelist())
    for part in ("Metadata/plate_1.gcode", "Metadata/plate_1.gcode.md5", "Metadata/slice_info.config",
                 "Metadata/model_settings.config", "Metadata/project_settings.config", "Metadata/plate_1.png",
                 "Metadata/plate_1.json", "3D/3dmodel.model", "[Content_Types].xml", "_rels/.rels"):
        assert part in names, part
    # 04 section 5.1: the plate thumbnails are the only images (the GL-rendered no_light/top/pick ones are not produced)
    assert {n for n in names if n.lower().endswith((".png", ".jpg", ".jpeg"))} == {"Metadata/plate_1.png", "Metadata/plate_1_small.png"}


def test_the_gcode_part_is_the_engines_gcode_and_the_md5_matches(a1_file):
    r, path, _ = a1_file
    z = zipfile.ZipFile(path)
    gcode = z.read("Metadata/plate_1.gcode")
    assert gcode == open(r.gcode_path, "rb").read()
    assert z.read("Metadata/plate_1.gcode.md5").decode().strip().lower() == hashlib.md5(gcode).hexdigest()


def test_the_plate_thumbnail_is_the_largest_image(a1_file):
    _, path, big = a1_file
    decoded = decode_png(zipfile.ZipFile(path).read("Metadata/plate_1.png"))
    assert np.array_equal(decoded, big)


def test_slice_info_carries_the_plate_data_the_firmware_reads(a1_file):
    r, path, _ = a1_file
    xml = config_xml(zipfile.ZipFile(path), "Metadata/slice_info.config")
    s = r.stats
    assert meta(xml, "index") == "1"
    assert meta(xml, "prediction") == str(int(s["time_s"]["normal"]))                  # gcode_prediction
    assert abs(float(meta(xml, "weight")) - sum(f["g"] for f in s["filament_per_extruder"])) < 0.006   # gcode_weight
    assert meta(xml, "printer_model_id") == "N2S"                                      # Bambu Lab A1
    assert meta(xml, "nozzle_diameters") == "0.4"
    assert meta(xml, "label_object_enabled") == "true"                                 # is_label_object_enabled
    assert meta(xml, "support_used") == "false" and meta(xml, "outside") == "false"
    assert meta(xml, "filament_maps") == "1"
    assert float(meta(xml, "first_layer_time")) > 0
    assert 'identify_id="1" name="cube" skipped="false"' in xml
    f = re.search(r'<filament id="1"[^>]*type="PLA"[^>]*color="(#[0-9A-Fa-f]{6})"[^>]*used_m="([\d.]+)" used_g="([\d.]+)"', xml)
    assert f, xml                                                                      # parse_filament_info
    assert abs(float(f.group(3)) - s["filament_per_extruder"][0]["g"]) < 0.006
    assert abs(float(f.group(2)) - s["filament_per_extruder"][0]["mm"] / 1000.0) < 0.006
    assert re.search(r'<layer_filament_list filament_list="0" layer_ranges="0 \d+"', xml)  # layer_filaments
    assert '<nozzle id="0"' in xml                                                      # nozzle info


def test_a_sliced_only_file_holds_the_toolpaths_and_no_model(a1_file, tmp_path):
    """What a slicer exports for printing: Bambu Studio shows it as sliced, instead of opening a project to slice again."""
    r, full, _ = a1_file
    path = tmp_path / "sliced.gcode.3mf"
    r.write_gcode_3mf(str(path), {"plate_name": "Plate A", "sliced_only": True})
    z, whole = zipfile.ZipFile(path), zipfile.ZipFile(full)
    assert not [n for n in z.namelist() if n.startswith("3D/Objects/")]
    assert [n for n in whole.namelist() if n.startswith("3D/Objects/")]
    assert "<object " not in z.read("3D/3dmodel.model").decode()
    assert z.read("Metadata/plate_1.gcode") == whole.read("Metadata/plate_1.gcode")
    for part in ("Metadata/plate_1.gcode.md5", "Metadata/slice_info.config", "Metadata/plate_1.png",
                 "Metadata/project_settings.config"):
        assert part in z.namelist(), part
    settings = z.read("Metadata/model_settings.config").decode()
    assert "<object " not in settings and 'value="Metadata/plate_1.gcode"' in settings and "Plate A" in settings
    with pytest.raises(TypeError, match="sliced_only"):
        r.write_gcode_3mf(str(path), {"sliced_only": 1})


def test_the_plate_name_reaches_model_settings(a1_file):
    _, path, _ = a1_file
    assert "Plate A" in config_xml(zipfile.ZipFile(path), "Metadata/model_settings.config")


def test_orcas_own_reader_opens_the_file(a1_file):
    """Round trip: load_bbs_3mf (the code Orca and Bambu Studio open a .gcode.3mf with) reads our file."""
    r, path, _ = a1_file
    summary = NATIVE._load_3mf_summary(str(path))
    assert summary["ok"] and summary["is_bbl_3mf"]
    assert summary["object_names"] == ["cube"] and summary["config_keys"] > 500
    p = summary["plates"][0]
    assert p["plate_name"] == "Plate A"
    assert p["gcode_prediction"] == str(int(r.stats["time_s"]["normal"]))
    assert p["gcode_weight"] == "%.2f" % sum(f["g"] for f in r.stats["filament_per_extruder"])
    assert p["printer_model_id"] == "N2S" and p["nozzle_diameters"] == "0.4"
    assert p["is_label_object_enabled"] is True and p["filament_maps"] == [1]
    assert [(f["id"], f["type"]) for f in p["filaments"]] == [(0, "PLA")]


def test_a_multi_nozzle_multi_filament_plate_round_trips(tmp_path):
    printer = bbl_profiles.resolve("machine", "Bambu Lab H2D 0.4 nozzle")
    process = bbl_profiles.resolve("process", "0.20mm Standard @BBL H2D")
    filament = bbl_profiles.resolve("filament", "Bambu PLA Basic @BBL H2D")
    flat = sc.normalize_config(sc.compose_config(printer, process, [filament, filament], {
        "flush_volumes_matrix": "0,100,100,0,0,100,100,0", "flush_multiplier": "1,1", "filament_map": "1,2",
        "nozzle_volume_type": "Standard,High Flow"}))["config"]
    j = sc.SliceJob()
    j.set_config(flat)
    j.add_object("left", *box(100, 100, size=15.0))
    j.add_object("right", *box(150, 100, size=15.0), extruder=2)
    r = j.run()
    path = tmp_path / "h2d.gcode.3mf"
    r.write_gcode_3mf(str(path))
    z = zipfile.ZipFile(path)
    xml = config_xml(z, "Metadata/slice_info.config")
    # the writer separates the map with spaces; the automatic mapping decides which filament goes to which nozzle,
    # and the file must say what the G-code did (moves.nozzle)
    maps = [int(v) for v in meta(xml, "filament_maps").split()]
    assert sorted(maps) == [1, 2] and meta(xml, "nozzle_diameters") == "0.4,0.4"
    m = r.moves
    ext = m["type"] == sc.enums()["move_type"]["Extrude"]
    for f in (0, 1):
        assert set(np.unique(m["nozzle"][ext & (m["filament"] == f)]).tolist()) == {maps[f] - 1}
    assert xml.count("<filament id=") == 2 and xml.count("<nozzle id=") == 2
    assert 'volume_type="Standard"' in xml and 'volume_type="High Flow"' in xml
    assert "<layer_filament_list" in xml and meta(xml, "limit_filament_maps") is not None
    summary = NATIVE._load_3mf_summary(str(path))
    assert summary["ok"] and summary["object_names"] == ["left", "right"]
    assert summary["plates"][0]["filament_maps"] == maps and len(summary["plates"][0]["filaments"]) == 2


def test_a_plain_printer_slice_writes_a_3mf_too(tmp_path):
    r = cube_case.build_job(sc).run()
    path = tmp_path / "cube.gcode.3mf"
    r.write_gcode_3mf(str(path))
    assert NATIVE._load_3mf_summary(str(path))["ok"]
    names = zipfile.ZipFile(path).namelist()
    assert "Metadata/plate_1.gcode" in names and "Metadata/plate_1.png" not in names  # no image was given
    # the dialect flag is restored for whatever runs next
    assert NATIVE._glue_state()["is_bbl_processor"] is False


def test_plate_meta_is_validated(tmp_path):
    r = cube_case.build_job(sc).run()
    with pytest.raises(TypeError):
        r.write_gcode_3mf(str(tmp_path / "x.3mf"), "name")
    with pytest.raises(TypeError):
        r.write_gcode_3mf(str(tmp_path / "x.3mf"), {"plate_name": 3})
    r.write_gcode_3mf(str(tmp_path / "ok.3mf"), None)


def test_an_unwritable_path_is_an_engine_error_and_frees_the_engine_lock(tmp_path):
    r = cube_case.build_job(sc).run()
    with pytest.raises(sc.EngineError):
        r.write_gcode_3mf(str(tmp_path / "no" / "such" / "dir" / "x.3mf"))
    follow_up = cube_case.build_job(sc)
    follow_up.start()  # the writer's guard released the lock on the error path: no Busy
    follow_up.result()
    r.write_gcode_3mf(str(tmp_path / "ok.3mf"))


def test_a_failing_plate_capture_keeps_the_slice_and_only_loses_the_3mf(tmp_path):
    """The data for the .gcode.3mf is a by-product of the job: if capturing it fails, the G-code, moves and stats are
    still delivered, a warning says what is missing and write_gcode_3mf raises EngineError."""
    NATIVE._fail_plate_snapshots(True)
    try:
        r = cube_case.build_job(sc).run()
    finally:
        NATIVE._fail_plate_snapshots(False)
    assert cube_case.diff_against_reference(open(r.gcode_path, errors="replace").read()) == []
    assert r.stats["layer_count"] > 0
    warned = [w for w in r.warnings if w["code"] == "engine" and ".gcode.3mf" in w["message"]]
    assert len(warned) == 1 and warned[0]["level"] == "warning"
    with pytest.raises(sc.EngineError) as err:
        r.write_gcode_3mf(str(tmp_path / "x.3mf"))
    assert err.value.detail == "no plate"
    # and the next job captures again
    again = cube_case.build_job(sc).run()
    assert not [w for w in again.warnings if ".gcode.3mf" in w["message"]]
    again.write_gcode_3mf(str(tmp_path / "y.3mf"))


def test_the_writer_takes_the_engine_lock(tmp_path):
    r = cube_case.build_job(sc).run()
    running = cube_case.build_job(sc)
    running.start()
    with pytest.raises(sc.Busy):
        r.write_gcode_3mf(str(tmp_path / "x.3mf"))
    running.cancel()
    try:
        running.result()
    except sc.Cancelled:
        pass
    r.write_gcode_3mf(str(tmp_path / "x.3mf"))


def test_the_result_writes_after_its_job_is_gone(tmp_path):
    import gc

    j = cube_case.build_job(sc)
    r = j.run()
    del j
    gc.collect()
    r.write_gcode_3mf(str(tmp_path / "late.3mf"))
    assert NATIVE._load_3mf_summary(str(tmp_path / "late.3mf"))["ok"]


# --- repeated writes from one live result -------------------------------------------------------------------------
# store_bbs_3mf rewrites PlateData::gcode_file to the in-archive name, so a snapshot that is written twice used to lose
# Metadata/plate_1.gcode, its md5 and the sliced-plate data the second time (plate_glue.cpp restores it after each write).

REQUIRED_PARTS = ("Metadata/plate_1.gcode", "Metadata/plate_1.gcode.md5", "Metadata/plate_1.json", "Metadata/slice_info.config",
                  "Metadata/model_settings.config", "Metadata/project_settings.config", "3D/3dmodel.model",
                  "[Content_Types].xml", "_rels/.rels")


def entries(path):
    with zipfile.ZipFile(path) as z:
        assert z.testzip() is None
        return {n: z.read(n) for n in z.namelist()}


def test_a_result_writes_its_3mf_again_to_other_paths_and_to_the_same_path(tmp_path):
    big = image(64, 64, 7)
    r = a1([image(16, 16), big])
    gcode = open(r.gcode_path, "rb").read()
    paths = [tmp_path / "one.gcode.3mf", tmp_path / "two.gcode.3mf", tmp_path / "one.gcode.3mf", tmp_path / "two.gcode.3mf",
             tmp_path / "three.gcode.3mf"]
    written = []
    for p in paths:
        r.write_gcode_3mf(str(p), {"plate_name": "Plate A"})   # the same path again replaces the file (the writer goes through .tmp)
        e = entries(p)
        for part in REQUIRED_PARTS + ("Metadata/plate_1.png", "Metadata/plate_1_small.png"):
            assert part in e, (p.name, part)
        assert e["Metadata/plate_1.gcode"] == gcode
        assert e["Metadata/plate_1.gcode.md5"].decode().strip().lower() == hashlib.md5(gcode).hexdigest()
        assert NATIVE._load_3mf_summary(str(p))["ok"]
        written.append(e)
    first = written[0]
    for e in written[1:]:
        assert e["Metadata/plate_1.gcode"] == first["Metadata/plate_1.gcode"]
        # the whole archive is the same, not only the G-code: nothing the writer consumed is left changed in the snapshot
        assert e == first
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]


def test_the_plate_name_of_each_write_is_its_own(tmp_path):
    r = a1()
    r.write_gcode_3mf(str(tmp_path / "a.gcode.3mf"), {"plate_name": "First"})
    r.write_gcode_3mf(str(tmp_path / "b.gcode.3mf"), {"plate_name": "Second"})
    r.write_gcode_3mf(str(tmp_path / "c.gcode.3mf"))
    a, b, c = (entries(tmp_path / f"{n}.gcode.3mf")["Metadata/model_settings.config"].decode() for n in "abc")
    assert 'value="First"' in a and 'value="Second"' not in a
    assert 'value="Second"' in b and 'value="First"' not in b
    assert 'value="First"' not in c and 'value="Second"' not in c


def test_the_other_accessors_survive_repeated_calls(tmp_path):
    r = a1([image(16, 16)])
    r.write_gcode_3mf(str(tmp_path / "x.gcode.3mf"))
    plain = [tmp_path / "p1.gcode", tmp_path / "p2.gcode", tmp_path / "p1.gcode"]
    for p in plain:
        r.write_gcode(str(p))
        r.write_gcode_3mf(str(tmp_path / "y.gcode.3mf"))        # interleaved with the plain writer
    on_disk = open(r.gcode_path, "rb").read()
    assert all(p.read_bytes() == on_disk for p in plain)
    for _ in range(3):
        assert r.stats == r.stats
        assert r.warnings == r.warnings
        assert r.output_filename("cube") == r.output_filename("cube")
        assert r.gcode_path and open(r.gcode_path, "rb").read() == on_disk
        for key, arr in r.moves.items():
            assert np.array_equal(arr, r.moves[key]), key
        for key, arr in r.layers.items():
            assert np.array_equal(arr, r.layers[key]), key
        assert np.array_equal(r.gcode_line_ends, r.gcode_line_ends)
    assert entries(tmp_path / "y.gcode.3mf")["Metadata/plate_1.gcode"] == on_disk


def test_a_failed_write_does_not_spoil_the_next_one(tmp_path):
    r = a1()
    with pytest.raises(sc.EngineError):
        r.write_gcode_3mf(str(tmp_path / "no" / "such" / "dir" / "x.gcode.3mf"))
    r.write_gcode_3mf(str(tmp_path / "ok.gcode.3mf"))
    assert entries(tmp_path / "ok.gcode.3mf")["Metadata/plate_1.gcode"] == open(r.gcode_path, "rb").read()
