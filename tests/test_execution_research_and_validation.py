"""Comprehensive tests for Sections 4, 5, and 7:
- Section 4: Autonomous long-running execution (`tools/long_running_ops.py`)
- Section 5: Browser and web research reliability (`tools/web_ops.py`, `tools/browser_ops.py`, `tools/research_ops.py`)
- Section 7: 9-point artifact validation (`tools/artifact_validation.py`, `tools/artifact_ops.py`, `tools/file_ops.py`)
"""

from __future__ import annotations

import base64
import json
import os
import struct
import zipfile
from pathlib import Path

import fitz  # PyMuPDF
import openpyxl
import pytest
from docx import Document as DocxDocument
from PIL import Image, ImageDraw
from pptx import Presentation

import tools.artifact_ops as artifact_ops
import tools.browser_ops as browser_ops
import tools.file_ops as file_ops
import tools.long_running_ops as long_running_ops
import tools.research_ops as research_ops
import tools.web_ops as web_ops
from tools.artifact_validation import validate_artifact_file
from tools.database_ops import init_db


def _make_rich_png(path: Path, width: int = 96, height: int = 96) -> Path:
    img = Image.new("RGBA", (width, height), (24, 42, 74, 255))
    draw = ImageDraw.Draw(img)
    pad1 = max(2, min(width, height) // 8)
    pad2 = max(4, min(width, height) // 4)
    draw.rectangle([pad1, pad1, width - pad1, height - pad1], fill=(220, 120, 40, 255), outline=(255, 255, 255, 255))
    draw.ellipse([pad2, pad2, width - pad2, height - pad2], fill=(40, 190, 130, 255))
    img.save(path, format="PNG")
    return path


def _make_synthetic_blend(path: Path, include_endb: bool = True) -> Path:
    header = b"BLENDER-v402"
    # Block header: 4-byte code, 4-byte size, 8-byte old_addr, 4-byte sdna_index, 4-byte count (little-endian '-')
    data_payload = b"\x01\x02\x03\x04" * 16
    data_block = b"DATA" + struct.pack("<IQI", len(data_payload), 0x1000, 0) + struct.pack("<I", 1) + data_payload
    dna_payload = b"SDNA" + b"NAME" + b"\x00" * 32
    dna_block = b"DNA1" + struct.pack("<IQI", len(dna_payload), 0x2000, 0) + struct.pack("<I", 1) + dna_payload
    end_block = (b"ENDB" + struct.pack("<IQI", 0, 0, 0) + struct.pack("<I", 0)) if include_endb else b""
    path.write_bytes(header + data_block + dna_block + end_block)
    return path


# ============================================================================
# SECTION 7: Better Artifact Validation (9-Point Verification)
# ============================================================================


def test_artifact_validation_png_valid_vs_blank_and_corrupted(tmp_path):
    valid_png = _make_rich_png(tmp_path / "render_ok.png")
    report_ok = validate_artifact_file(valid_png, expected_type="png")
    assert report_ok["valid"] is True
    assert all(check["passed"] for check in report_ok["checks"].values())
    assert report_ok["metadata"]["width"] == 96
    assert report_ok["metadata"]["height"] == 96

    # Solid black image must fail renderability check
    black_png = tmp_path / "render_black.png"
    Image.new("RGB", (96, 96), (0, 0, 0)).save(black_png, format="PNG")
    report_black = validate_artifact_file(black_png, expected_type="png")
    assert report_black["valid"] is False
    assert report_black["checks"]["renderability"]["passed"] is False
    assert "black" in report_black["checks"]["renderability"]["detail"].lower()

    # Truncated PNG missing IEND trailer must fail corruption detection
    trunc_png = tmp_path / "render_trunc.png"
    raw_bytes = valid_png.read_bytes()
    trunc_png.write_bytes(raw_bytes[:-16])
    report_trunc = validate_artifact_file(trunc_png, expected_type="png")
    assert report_trunc["valid"] is False
    assert report_trunc["checks"]["corruption_detection"]["passed"] is False


def test_artifact_validation_detects_extension_spoofing(tmp_path):
    spoofed_pdf = tmp_path / "report.pdf"
    spoofed_pdf.write_text(
        "<!DOCTYPE html><html><body><h1>404 Not Found</h1><p>Error downloading PDF</p></body></html>",
        encoding="utf-8",
    )
    report = validate_artifact_file(spoofed_pdf, expected_type="pdf")
    assert report["valid"] is False
    assert report["checks"]["format_and_mime"]["passed"] is False
    assert "html" in report["checks"]["format_and_mime"]["detail"].lower()


def test_artifact_validation_pdf_docx_xlsx_pptx(tmp_path):
    # 1. PDF
    pdf_path = tmp_path / "doc.pdf"
    doc = fitz.open()
    page = doc.new_page(width=400, height=300)
    page.insert_text((36, 72), "Ciel Autonomous Verification Report")
    page.draw_rect(fitz.Rect(30, 90, 220, 180), color=(0.1, 0.4, 0.8), fill=(0.8, 0.9, 1.0))
    doc.save(str(pdf_path))
    doc.close()

    pdf_report = validate_artifact_file(pdf_path, expected_type="pdf")
    assert pdf_report["valid"] is True
    assert pdf_report["metadata"]["page_count"] == 1

    # 2. DOCX
    docx_path = tmp_path / "spec.docx"
    wdoc = DocxDocument()
    wdoc.add_heading("Architecture Specification", level=1)
    wdoc.add_paragraph("Verified document generation with structural validation.")
    wdoc.save(str(docx_path))

    docx_report = validate_artifact_file(docx_path, expected_type="docx")
    assert docx_report["valid"] is True
    assert docx_report["metadata"]["paragraph_count"] >= 2

    # 3. XLSX
    xlsx_path = tmp_path / "metrics.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Benchmarks"
    ws.append(["Metric", "Score"])
    ws.append(["Latency_ms", 12.4])
    wb.save(str(xlsx_path))
    wb.close()

    xlsx_report = validate_artifact_file(xlsx_path, expected_type="xlsx")
    assert xlsx_report["valid"] is True
    assert "Benchmarks" in xlsx_report["metadata"]["sheets"]

    # 4. PPTX
    pptx_path = tmp_path / "deck.pptx"
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[0])
    slide.shapes.title.text = "System Review"
    prs.save(str(pptx_path))

    pptx_report = validate_artifact_file(pptx_path, expected_type="pptx")
    assert pptx_report["valid"] is True
    assert pptx_report["metadata"]["slide_count"] == 1


def test_artifact_validation_3d_obj_stl_gltf_and_blend(tmp_path):
    # 1. OBJ with missing texture dependency vs resolved dependency
    obj_path = tmp_path / "mesh.obj"
    mtl_path = tmp_path / "mesh.mtl"
    tex_path = tmp_path / "albedo.png"

    mtl_path.write_text("newmtl Mat0\nKd 0.8 0.8 0.8\nmap_Kd albedo.png\n", encoding="utf-8")
    obj_content = (
        "mtllib mesh.mtl\n"
        "o Pyramid\n"
        "v 0.0 0.0 0.0\n"
        "v 1.0 0.0 0.0\n"
        "v 0.0 1.0 0.0\n"
        "v 0.0 0.0 1.0\n"
        "usemtl Mat0\n"
        "f 1 2 3\n"
        "f 1 2 4\n"
        "f 2 3 4\n"
        "f 1 3 4\n"
    )
    obj_path.write_text(obj_content, encoding="utf-8")

    # Missing albedo.png -> fails dependency_validation
    rep_missing_tex = validate_artifact_file(obj_path)
    assert rep_missing_tex["valid"] is False
    assert rep_missing_tex["checks"]["dependency_validation"]["passed"] is False
    assert "albedo.png" in rep_missing_tex["checks"]["dependency_validation"]["detail"]

    # Create albedo.png -> passes all 9 checks
    _make_rich_png(tex_path, 32, 32)
    rep_obj_ok = validate_artifact_file(obj_path)
    assert rep_obj_ok["valid"] is True
    assert rep_obj_ok["metadata"]["vertex_count"] == 4
    assert rep_obj_ok["metadata"]["face_count"] == 4

    # Out-of-bounds face vertex index -> fails internal_structure
    bad_obj = tmp_path / "bad_mesh.obj"
    bad_obj.write_text(obj_content + "f 1 2 99\n", encoding="utf-8")
    rep_bad_obj = validate_artifact_file(bad_obj)
    assert rep_bad_obj["valid"] is False
    assert rep_bad_obj["checks"]["internal_structure"]["passed"] is False

    # 2. Binary STL
    stl_path = tmp_path / "part.stl"
    stl_header = b"Binary STL test".ljust(80, b"\x00")
    tri_count = struct.pack("<I", 1)
    # Normal (0,0,1), v1(0,0,0), v2(1,0,0), v3(0,1,0.5), attr=0
    facet = struct.pack("<12fH", 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.5, 0)
    stl_path.write_bytes(stl_header + tri_count + facet)
    rep_stl = validate_artifact_file(stl_path)
    assert rep_stl["valid"] is True
    assert rep_stl["metadata"]["triangle_count"] == 1

    # 3. glTF with external buffer dependency
    gltf_path = tmp_path / "scene.gltf"
    bin_path = tmp_path / "scene.bin"
    gltf_json = {
        "asset": {"version": "2.0", "generator": "CielTest"},
        "buffers": [{"uri": "scene.bin", "byteLength": 36}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
        "nodes": [{"mesh": 0}],
        "scenes": [{"nodes": [0]}],
    }
    gltf_path.write_text(json.dumps(gltf_json), encoding="utf-8")
    rep_gltf_missing = validate_artifact_file(gltf_path)
    assert rep_gltf_missing["valid"] is False
    assert rep_gltf_missing["checks"]["dependency_validation"]["passed"] is False

    bin_path.write_bytes(b"\x00" * 36)
    rep_gltf_ok = validate_artifact_file(gltf_path)
    assert rep_gltf_ok["valid"] is True

    # 4. Blender .blend binary validation (header, DNA1, ENDB)
    blend_ok = _make_synthetic_blend(tmp_path / "scene_ok.blend", include_endb=True)
    rep_blend_ok = validate_artifact_file(blend_ok, check_reopen=False)
    assert rep_blend_ok["valid"] is True
    assert rep_blend_ok["metadata"]["blender_version"] in ("4.02", "402")

    blend_trunc = _make_synthetic_blend(tmp_path / "scene_trunc.blend", include_endb=False)
    rep_blend_trunc = validate_artifact_file(blend_trunc, check_reopen=False)
    assert rep_blend_trunc["valid"] is False
    assert rep_blend_trunc["checks"]["corruption_detection"]["passed"] is False


def test_create_artifact_and_send_to_telegram_validate_deliverables(tmp_path, monkeypatch):
    monkeypatch.setattr(artifact_ops, "ARTIFACTS_DIR", tmp_path)

    ok_res = artifact_ops.create_artifact(
        name="design_notes",
        content="# System Notes\n\nAll validation invariants verified.\n",
        file_type="md",
    )
    assert "Artifact created and validated successfully" in ok_res
    assert "__SEND_FILE__:" in artifact_ops.get_latest_artifact()

    bad_res = artifact_ops.create_artifact(
        name="corrupt_pdf",
        content="<!DOCTYPE html><html><body>Not a PDF</body></html>",
        file_type="pdf",
    )
    assert "Error creating artifact" in bad_res
    assert "Validation failed" in bad_res

    # send_to_telegram blocks corrupted PNG and allows valid PNG
    bad_png = tmp_path / "corrupt.png"
    bad_png.write_bytes(b"\x89PNG\r\n\x1a\ntruncated")
    tg_bad = file_ops.send_to_telegram(str(bad_png), confirm_func=lambda *_: True)
    assert tg_bad.startswith("Error:")

    good_png = _make_rich_png(tmp_path / "valid.png")
    tg_good = file_ops.send_to_telegram(str(good_png), confirm_func=lambda *_: True)
    assert tg_good.startswith("__SEND_FILE__:")


# ============================================================================
# SECTION 4: Autonomous Long-Running Execution
# ============================================================================


def test_domain_progress_parsers_and_failure_diagnosis():
    # Blender render progress
    b_log = [
        "Fra:1 Mem:42.10M (Peak 45.00M) | Time:00:01.10 | Sample 16/64",
        "Saved: '/tmp/render_0001.png'",
        "Fra:2 Mem:43.00M (Peak 45.00M) | Time:00:01.20 | Sample 32/64",
    ]
    b_prog = long_running_ops.parse_job_progress(
        "blender_render",
        b_log,
        "blender -b scene.blend -s 1 -e 2 -a",
        {},
    )
    assert 50.0 < b_prog["progress_pct"] < 90.0
    assert b_prog["checkpoint_updates"]["last_completed_frame"] == 1
    assert b_prog["checkpoint_updates"]["last_saved_output"] == "/tmp/render_0001.png"

    # Blender build progress
    build_prog = long_running_ops.parse_job_progress(
        "blender_build",
        ["[ 64%] Building CXX object source/blender/blenkernel/CMakeFiles/bf_blenkernel.dir/intern/scene.cc.o"],
        "cmake --build build",
        {},
    )
    assert build_prog["progress_pct"] == 64.0

    # Download progress
    dl_prog = long_running_ops.parse_job_progress(
        "download",
        ["  78% 120M  14.2MB/s  eta 00:08"],
        "curl -LO https://example.com/archive.tar.gz",
        {},
    )
    assert dl_prog["progress_pct"] == 78.0

    # Failure diagnosis
    diag_oom = long_running_ops.diagnose_job_failure(
        "blender_render", 1, ["RuntimeError: CUDA out of memory while allocating buffer"]
    )
    assert diag_oom["category"] == "oom_or_gpu"
    assert diag_oom["recoverable"] is True

    diag_net = long_running_ops.diagnose_job_failure(
        "download", 1, ["curl: (56) OpenSSL SSL_read: Connection reset by peer"]
    )
    assert diag_net["category"] == "network_transient"
    assert diag_net["recoverable"] is True


def test_long_running_job_checkpoint_retry_artifact_verification_and_notifications(tmp_path, monkeypatch):
    init_db()
    jobs_dir = tmp_path / "jobs"
    notif_file = tmp_path / "notifications.json"
    monkeypatch.setattr(long_running_ops, "JOBS_DIR", jobs_dir)
    monkeypatch.setattr(long_running_ops, "NOTIFICATIONS_FILE", notif_file)
    manager = long_running_ops.LongRunningJobManager()
    monkeypatch.setattr(long_running_ops, "JOB_MANAGER", manager)

    # Create a helper Python script that simulates a 2-frame Blender render:
    # - Parses `-s <start_frame>` and `-e <end_frame>`
    # - On frame 1, saves a valid PNG (`frame_0001.png`) and prints `Saved: '<path>'`
    # - If a marker file `first_attempt_done` does not exist yet, it simulates a transient crash after frame 1
    # - On retry (which long_running_ops rewrites to `-s 2 -e 2`), it renders `frame_0002.png` and exits 0.
    sim_script = tmp_path / "sim_blender_render.py"
    frame1_path = tmp_path / "frame_0001.png"
    frame2_path = tmp_path / "frame_0002.png"
    marker_path = tmp_path / "first_attempt_done.txt"

    sim_script.write_text(
        f"""import sys
from pathlib import Path
from PIL import Image, ImageDraw

args = sys.argv[1:]
start_frame = int(args[args.index('-s') + 1]) if '-s' in args else 1
end_frame = int(args[args.index('-e') + 1]) if '-e' in args else 2

def save_frame(num, path):
    img = Image.new('RGB', (64, 64), (30 * num, 80, 140))
    draw = ImageDraw.Draw(img)
    draw.rectangle([8, 8, 56, 56], fill=(240, 160, 50), outline=(255, 255, 255))
    img.save(path, format='PNG')
    print(f"Fra:{{num}} Mem:32.00M | Sample 64/64", flush=True)
    print(f"Saved: '{{path}}'", flush=True)

for f in range(start_frame, end_frame + 1):
    target = Path({str(frame1_path)!r}) if f == 1 else Path({str(frame2_path)!r})
    save_frame(f, target)
    marker = Path({str(marker_path)!r})
    if f == 1 and not marker.exists():
        marker.write_text('crashed_once', encoding='utf-8')
        print('Connection reset by peer during frame synchronization', file=sys.stderr, flush=True)
        sys.exit(1)
""",
        encoding="utf-8",
    )

    py_exe = "/home/dharshan/Projects/ProjectYolo/.venv/bin/python"
    cmd = f"{py_exe} {sim_script} -b scene.blend -s 1 -e 2 -a"
    start_out = long_running_ops.long_running_job(
        action="start",
        name="Two-Frame Render",
        kind="blender_render",
        command=cmd,
        cwd=str(tmp_path),
        expected_artifacts=[str(frame1_path), str(frame2_path)],
        max_retries=2,
        notify=True,
    )
    assert "Started durable background job" in start_out
    job_id = start_out.split("`")[1]

    wait_out = long_running_ops.long_running_job(
        action="wait",
        job_id=job_id,
        timeout_seconds=15.0,
    )
    assert "**Status**: `completed`" in wait_out
    assert "**Attempt**: `2`" in wait_out

    state = manager.load_job(job_id)
    assert state is not None
    assert state["status"] == "completed"
    assert state["attempt"] == 2
    assert "-s 2" in state["active_command"]
    assert len(state["artifact_reports"]) == 2
    assert all(r["valid"] for r in state["artifact_reports"])

    # Verify completion notification was emitted
    assert notif_file.is_file()
    notifs = json.loads(notif_file.read_text(encoding="utf-8"))
    assert any(job_id in n.get("message", "") for n in notifs)

    # Verify log summarization works
    logs_out = long_running_ops.long_running_job(action="logs", job_id=job_id)
    assert "Log Summary" in logs_out
    assert "Saved:" in logs_out


def test_long_running_job_crash_recovery(tmp_path, monkeypatch):
    init_db()
    jobs_dir = tmp_path / "jobs_recover"
    monkeypatch.setattr(long_running_ops, "JOBS_DIR", jobs_dir)
    monkeypatch.setattr(long_running_ops, "NOTIFICATIONS_FILE", tmp_path / "notifs.json")
    manager = long_running_ops.LongRunningJobManager()
    monkeypatch.setattr(long_running_ops, "JOB_MANAGER", manager)

    # Simulate an orphaned job on disk whose PID is dead and whose exit_code.txt recorded 0
    orphan_id = "job_orphan01"
    job_dir = jobs_dir / orphan_id
    job_dir.mkdir(parents=True)
    art_file = _make_rich_png(tmp_path / "recovered_out.png", 48, 48)
    (job_dir / "job.log").write_text("=== [Attempt 1/2] ===\n1 passed in 0.05s\n", encoding="utf-8")
    (job_dir / "exit_code.txt").write_text("0\n", encoding="utf-8")
    orphan_state = {
        "job_id": orphan_id,
        "user_id": 1,
        "name": "Orphaned Test Suite",
        "kind": "test_suite",
        "command": "pytest -q",
        "active_command": "pytest -q",
        "cwd": str(tmp_path),
        "status": "running",
        "pid": 999999,  # non-existent PID
        "progress_pct": 50.0,
        "progress_stage": "running",
        "eta_seconds": None,
        "attempt": 1,
        "max_retries": 1,
        "exit_code": None,
        "checkpoint": {},
        "diagnosis": [],
        "log_path": str(job_dir / "job.log"),
        "log_summary": "",
        "expected_artifacts": [str(art_file)],
        "artifact_reports": [],
        "notify": False,
        "created_at": "2026-11-05 04:00:00",
        "updated_at": "2026-11-05 04:00:05",
        "completed_at": None,
    }
    manager._persist_state(orphan_state)

    rec_out = long_running_ops.long_running_job(action="recover")
    assert orphan_id in rec_out
    assert "status=completed" in rec_out

    reloaded = manager.load_job(orphan_id)
    assert reloaded is not None
    assert reloaded["status"] == "completed"
    assert reloaded["artifact_reports"][0]["valid"] is True


# ============================================================================
# SECTION 5: Better Browser and Web Research Reliability
# ============================================================================


def test_search_redirect_unwrapping_and_serp_extraction():
    target = "https://docs.blender.org/manual/en/latest/render/cycles/index.html?utm_source=bing&section=gpu"
    encoded_u = "a1" + base64.urlsafe_b64encode(target.encode("utf-8")).decode("ascii").rstrip("=")
    bing_redirect = f"https://www.bing.com/ck/a?!&&p=123&u={encoded_u}&ntb=1"
    unwrapped_bing = web_ops._unwrap_search_redirect_url(bing_redirect)
    assert unwrapped_bing == "https://docs.blender.org/manual/en/latest/render/cycles/index.html?section=gpu"

    ddg_redirect = "https://duckduckgo.com/l/?uddg=https%3A%2F%2Fdocs.python.org%2F3%2Flibrary%2Fasyncio.html%3Futm_medium%3Dreferral"
    unwrapped_ddg = web_ops._unwrap_search_redirect_url(ddg_redirect)
    assert unwrapped_ddg == "https://docs.python.org/3/library/asyncio.html"

    serp_html = f"""
    <html><body>
      <ol id="b_results">
        <li class="b_algo">
          <h2><a href="{bing_redirect}">Cycles Renderer — Blender Manual</a></h2>
          <div class="b_caption"><p>2025-10-14 · Official documentation for Blender Cycles GPU rendering.</p></div>
        </li>
      </ol>
    </body></html>
    """
    results = web_ops.extract_search_results_from_html(serp_html, engine="bing")
    assert len(results) == 1
    assert results[0]["title"] == "Cycles Renderer — Blender Manual"
    assert results[0]["url"] == "https://docs.blender.org/manual/en/latest/render/cycles/index.html?section=gpu"
    assert results[0]["published_date"] == "2025-10-14"


def test_article_metadata_date_verification_js_hydration_and_seo_conflict():
    # Simulated Next.js page with empty root div, JSON-LD datePublished in 2020,
    # and misleading visible date claiming 2025.
    next_payload = {
        "props": {
            "pageProps": {
                "article": {
                    "title": "Deep Guide to Async Python",
                    "body": (
                        "Asyncio event loops coordinate coroutines, tasks, and network transports "
                        "with deterministic cancellation and structured task groups across services."
                    ),
                }
            }
        }
    }
    html = f"""
    <!DOCTYPE html>
    <html>
      <head>
        <title>Deep Guide to Async Python</title>
        <link rel="canonical" href="https://docs.python.org/3/howto/async-guide.html" />
        <meta name="author" content="Core Developer Team" />
        <script type="application/ld+json">
          {{
            "@context": "https://schema.org",
            "@type": "TechArticle",
            "headline": "Deep Guide to Async Python",
            "datePublished": "2020-02-15T10:00:00Z",
            "author": {{"@type": "Person", "name": "Core Developer Team"}}
          }}
        </script>
      </head>
      <body>
        <div id="__next"></div>
        <p>Updated on 2025-11-01</p>
        <script id="__NEXT_DATA__" type="application/json">{json.dumps(next_payload)}</script>
      </body>
    </html>
    """
    parsed = web_ops.extract_page_content_and_metadata(
        html=html,
        url="https://docs.python.org/3/howto/async-guide.html",
        max_age_days=365,
    )
    meta = parsed["metadata"]
    assert meta["title"] == "Deep Guide to Async Python"
    assert meta["author"] == "Core Developer Team"
    assert meta["published_date"] == "2020-02-15"
    assert meta["date_verification"]["source"] == "json_ld"
    assert meta["date_verification"]["has_conflict"] is True
    assert meta["quality_tier"] == "primary"
    # Verify hydrated content from __NEXT_DATA__ was extracted
    assert "structured task groups across services" in parsed["text"]
    # Verify both stale warning and date-conflict warning were triggered
    warnings_joined = " ".join(parsed["warnings"])
    assert "Stale source warning" in warnings_joined
    assert "Date conflict warning" in warnings_joined


def test_source_quality_ranking_prioritizes_primary_over_low_signal():
    raw_results = [
        {
            "title": "Random Pinterest Pin on Blender",
            "url": "https://www.pinterest.com/pin/12345/",
            "snippet": "Cool blender render",
            "published_date": "",
        },
        {
            "title": "Blender 4.3 Release Notes — blender.org",
            "url": "https://www.blender.org/download/releases/4-3/",
            "snippet": "Official Blender 4.3 release notes and new Cycles features.",
            "published_date": "2025-11-19",
        },
        {
            "title": "Community Blog Post",
            "url": "https://example-blog.dev/blender-tips",
            "snippet": "Tips for Blender 4.3 cycles rendering.",
            "published_date": "2025-10-01",
        },
    ]
    ranked = web_ops.rank_and_filter_search_results(
        raw_results,
        query="latest Blender 4.3 release notes",
        max_results=3,
    )
    assert ranked[0]["url"] == "https://www.blender.org/download/releases/4-3/"
    assert ranked[0]["quality_tier"] == "primary"
    assert ranked[-1]["quality_tier"] == "low_signal"


def test_browser_stale_lock_cleanup_and_challenge_detection(tmp_path):
    # Create a stale symlink lock pointing to a dead PID
    stale_lock = tmp_path / "lock"
    os.symlink("127.0.0.1:+999999", stale_lock)
    live_lock = tmp_path / ".parentlock"
    os.symlink(f"127.0.0.1:+{os.getpid()}", live_lock)

    removed = browser_ops._cleanup_stale_profile_locks(tmp_path)
    assert "lock" in removed
    assert not stale_lock.exists()
    assert live_lock.is_symlink()

    # Normal article mentioning recaptcha in script/body must NOT false-positive as CAPTCHA challenge
    normal_detected = browser_ops._detect_challenge_page(
        title="How to Configure Web Security — MDN",
        visible_text="This tutorial explains how reCAPTCHA scripts and CSP headers work in modern web forms." * 8,
        status_code=200,
    )
    assert normal_detected is False

    # Actual Cloudflare challenge interstitial MUST be detected
    challenge_detected = browser_ops._detect_challenge_page(
        title="Just a moment...",
        visible_text="Checking your browser before accessing example.com. Verify you are human.",
        status_code=403,
    )
    assert challenge_detected is True


def test_research_citation_tracking_conflict_detection_and_claim_verification(tmp_path, monkeypatch):
    state_file = tmp_path / "research_state.json"
    monkeypatch.setattr(research_ops, "RESEARCH_STATE_FILE", state_file)
    research_ops.research_clear()

    s1 = research_ops.research_store_summary(
        url="https://www.blender.org/download/releases/4-2/?utm_source=test",
        summary="Blender 4.2 LTS introduces EEVEE Next and supports 128 shader nodes per material.",
        title="Blender 4.2 LTS Official Release",
        published_date="2025-07-16",
        author="Blender Foundation",
    )
    assert "citation `[1]`" in s1
    assert "tier=primary" in s1

    # Store a second summary with conflicting number for the same metric subject
    s2 = research_ops.research_store_summary(
        url="https://example.org/unofficial-post",
        summary="Blender 4.2 LTS introduces EEVEE Next and supports 64 shader nodes per material.",
        title="Unofficial Summary",
        published_date="2025-08-01",
    )
    assert "citation `[2]`" in s2
    assert "Potential conflict" in s2

    bib = research_ops.research_citations(action="bibliography")
    assert "`[1]`" in bib
    assert "Blender 4.2 LTS Official Release" in bib
    assert "2025-07-16" in bib

    verify_out = research_ops.research_citations(
        action="verify_claim",
        claim="Blender 4.2 LTS introduces EEVEE Next shader nodes",
    )
    assert "SUPPORTED" in verify_out
    assert "`[1]`" in verify_out
