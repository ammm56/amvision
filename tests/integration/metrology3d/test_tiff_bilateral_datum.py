"""完整胶条 TIFF 到双侧基准代表区；不是四条完整量值或物理标定验收。"""

import json
import os
from pathlib import Path

import numpy as np
import pytest
import tifffile

from amvar_node_sdk.cloud.contracts.bilateral_datum3d import BilateralDatumParameters
from amvar_node_sdk.cloud.contracts.bilateral_thickness3d import (
    BilateralThicknessParameters,
)
from amvar_node_sdk.cloud.contracts.geometry3d import CropCloudParameters
from amvar_node_sdk.cloud.contracts.geometry3d_observations import Features3d
from amvar_node_sdk.cloud.contracts.measurement3d_parameters import MedianStatistic
from amvar_node_sdk.cloud.contracts.point_cloud_runtime import FilterCloudValid
from backend.service.application.runtime.resource_scope import ResourceScope
from backend.service.application.workflows.point_cloud.runtime import get_cloud_runtime
from custom_nodes.metrology3d_nodes.shared.bilateral_datum import (
    prepare_bilateral_datum,
)
from custom_nodes.metrology3d_nodes.shared.crop_roi import crop_roi
from custom_nodes.metrology3d_nodes.shared.filter_valid import filter_valid
from custom_nodes.metrology3d_nodes.shared.fit_plane import fit_plane
from custom_nodes.metrology3d_nodes.shared.io.read_raster import read_raster_reference
from custom_nodes.metrology3d_nodes.shared.local_thickness import local_thickness
from custom_nodes.metrology3d_nodes.shared.thickness_result import serialize_thickness
from custom_nodes.metrology3d_nodes.shared.measurement_preview import (
    attach_measurements,
)
from amvar_node_sdk.cloud.contracts.measurement3d_evidence import MeasurementEvidence3d
from tests.test_metrology3d_preview import preview_policy
from custom_nodes.metrology3d_nodes.shared.measurement_statistics import exact_statistic
from scripts.metrology_glue_candidate import (
    FRAME,
    IDENTITY,
    OBJECTS,
    calibration,
    roi,
    thickness_parameters,
    boundary_parameters,
)
from amvar_node_sdk.cloud.contracts.thickness_contour import ThicknessContourSource
from custom_nodes.metrology3d_nodes.shared.bilateral_thickness_seams import (
    check_bilateral_thickness_seams,
)
from custom_nodes.metrology3d_nodes.shared.bilateral_thickness_section import (
    intersect_bilateral_half_surface,
)
from custom_nodes.metrology3d_nodes.shared.bilateral_thickness_windows import (
    intersect_bilateral_thickness_surface,
)
from custom_nodes.metrology3d_nodes.shared.boundary_surface import build_surface
from tests.point_cloud_support import create_resource_service, policy


def test_complete_tiff_bilateral_representative_regions(tmp_path):
    """每个代表区全部核心及双侧纸带；原像素来源完整，不筛选成功点。"""
    name = os.environ.get("AMVISION_TIFF_SAMPLE")
    if not name:
        pytest.skip("设置 AMVISION_TIFF_SAMPLE 核对完整胶条 TIFF")
    path = Path(name)
    before = path.stat()
    service = create_resource_service(tmp_path)
    with path.open("rb") as stream:
        metadata = service.storage.write_immutable_stream(
            object_prefix="projects/test/results/tiff",
            source_stream=stream,
            media_type="image/tiff",
            extension="tiff",
        ).metadata
    assert (
        metadata.checksum
        == "9eb5635e3b400e42b50f08e4eb236e5625038aed860e58d27511e805e625c8a9"
    )
    file = dict(
        transport_kind="storage",
        storage_ref="object-store",
        object_key=metadata.object_key,
        file_name="candidate.tiff",
        media_type="image/tiff",
        content_length=metadata.content_length,
        checksum_algorithm="sha256",
        checksum=metadata.checksum,
        immutable_version=metadata.immutable_version,
    )
    scope = ResourceScope(kind="bilateral-complete")
    runtime = get_cloud_runtime(
        scope,
        run_id="bilateral-complete",
        policy=policy(
            max_header_bytes=65536,
            max_decoded_bytes=512 * 1024**2,
            max_working_bytes=4 * 1024**3,
            max_live_array_bytes=1024**3,
            chunk_rows=65536,
            chunk_bytes=1024**2,
        ),
    )
    diagnostics = {}
    raw = None
    block = source = result = check = checks = None
    try:
        cloud, _ = read_raster_reference(
            runtime=runtime,
            object_store=service.storage,
            project_id="test",
            file=file,
            file_format="tiff",
            spec=calibration(),
            cancel=lambda: None,
        )
        cloud, _ = filter_valid(
            runtime,
            cloud,
            FilterCloudValid(finite_fields=("positions",), sentinels=()),
            cancel=lambda: None,
        )
        assert cloud.point_count == 80753374
        assert runtime.source_point_count(cloud) == 179550000
        raw = tifffile.memmap(path, mode="r")
        for case, label, (lo, hi), context in (
            ("J1", "J1", (110.0, 112.0), 0.0),
            ("J2", "J2", (110.0, 112.0), 0.0),
            ("J3", "J3", (85.0, 87.0), 0.0),
            ("J4", "J4", (85.0, 87.0), 0.0),
            ("J1-context", "J1", (110.0, 112.0), 0.1),
            ("J2-context", "J2", (110.0, 112.0), 0.1),
        ):
            old = thickness_parameters(label)
            x0, x1, a, b = OBJECTS[label]
            planes = []
            for side, span in (("a", a), ("b", b)):
                selected, _ = crop_roi(
                    runtime,
                    cloud,
                    CropCloudParameters.model_validate(
                        roi(f"{label}-{side}", *span, lo - context, hi + context)
                    ),
                    cancel=lambda: None,
                )
                config = old.windows[0].plane_fit.model_copy(
                    update={"feature_id": f"{label}-{side}"}
                )
                feature = fit_plane(
                    runtime, selected, config, cancel=lambda: None
                ).items[0]
                assert feature.valid, (label, side, feature.reason, feature.quality)
                assert feature.support.point_count == selected.point_count
                planes.append(feature)
            groups = Features3d(
                run_id=cloud.run_id,
                observation_id=cloud.observation_id,
                frame_id=FRAME,
                length_unit="mm",
                items=tuple(planes),
            )
            p = BilateralDatumParameters.model_validate(
                dict(
                    evaluation=dict(
                        frame_id=FRAME,
                        length_unit="mm",
                        origin=[0, 0, 0],
                        rotation=IDENTITY,
                    ),
                    **{
                        f"side_{side}": dict(
                            feature_id=f"{label}-{side}",
                            u=sum(span) / 2,
                            support_radius=old.support_radius,
                            reference_policy=dict(kind="measured-support"),
                            quality_policy=old.quality_policy,
                        )
                        for side, span in (("a", a), ("b", b))
                    },
                )
            )
            margin = (x1 - x0) * 0.2
            core, _ = crop_roi(
                runtime,
                cloud,
                CropCloudParameters.model_validate(
                    roi(f"{label}-core", x0 + margin, x1 - margin, lo, hi)
                ),
                cancel=lambda: None,
            )
            # 独立原像素身份 oracle，使用已公开 float32 存传精度确定 ROI 归属。
            columns = np.arange(9000)
            columns = columns[
                ((columns * 0.01).astype(np.float32) >= x0 + margin)
                & ((columns * 0.01).astype(np.float32) <= x1 - margin)
            ]
            rows = np.arange(19950)
            rows = rows[
                ((rows * 0.01).astype(np.float32) >= lo)
                & ((rows * 0.01).astype(np.float32) <= hi)
            ]
            yy, xx = np.nonzero(np.asarray(raw[np.ix_(rows, columns)]))
            expected = rows[yy] * 9000 + columns[xx]
            assert core.point_count == len(expected)
            distances = np.empty(core.point_count)
            failed, first_failed = 0, None
            anchor_failures = {}
            baseline = runtime.budget.used
            with prepare_bilateral_datum(
                runtime,
                (groups,),
                p,
                observation_id=cloud.observation_id,
                cancel=lambda: None,
            ) as datum:
                with runtime.borrow(core) as view:
                    for start in range(0, core.point_count, 4096):
                        stop = min(core.point_count, start + 4096)
                        source = view.source_indices(start, stop)
                        np.testing.assert_array_equal(source, expected[start:stop])
                        block = view.chunk(start, stop)
                        np.testing.assert_array_equal(
                            block["raw_samples"].reshape(-1),
                            raw[source // 9000, source % 9000],
                        )
                        with datum.measure(
                            np.asarray(block["positions"]), cancel=lambda: None
                        ) as result:
                            distances[start:stop] = result.distances
                            for side, checks in (
                                ("a", result.side_a),
                                ("b", result.side_b),
                            ):
                                for check in checks:
                                    if check.state.value >= 2:
                                        c = check.support.coverage
                                        anchor_failures[(side, check.v)] = dict(
                                            side=side,
                                            v=check.v,
                                            state=check.state.name,
                                            failed_checks=check.failed_checks,
                                            covered=c.covered,
                                            count=c.count,
                                            nearest_distance=c.nearest_distance,
                                            triangle_edge=c.triangle_edge,
                                            max_residual=c.max_residual,
                                        )
                            for i in range(stop - start):
                                if result.reason(i):
                                    failed += 1
                                    first_failed = (
                                        int(source[i])
                                        if first_failed is None
                                        else min(first_failed, int(source[i]))
                                    )
                        block = source = result = check = checks = None
            assert runtime.budget.used == baseline
            assert np.isfinite(distances).all()
            distances_by_source = distances.copy()
            median = exact_statistic(
                distances, MedianStatistic(kind="median"), cancel=lambda: None
            )
            # 两个不重叠评价窗使用同一已审支持范围；经正式归窗汇总对照完整逐点结果。
            windows = []
            for index, interval in enumerate(
                ((lo, (lo + hi) / 2), ((lo + hi) / 2, hi))
            ):
                datum = p.model_dump(mode="json")
                fits = {}
                for side in ("a", "b"):
                    feature_id = f"{label}-w{index}-{side}"
                    datum[f"side_{side}"]["feature_id"] = feature_id
                    fits[f"plane_fit_{side}"] = {
                        **old.windows[0].plane_fit.model_dump(mode="json"),
                        "feature_id": feature_id,
                    }
                windows.append(
                    dict(
                        window_id=f"{label}-w{index}",
                        interval=interval,
                        datum=datum,
                        side_a=roi(f"{label}-a", *a, lo - context, hi + context),
                        side_b=roi(f"{label}-b", *b, lo - context, hi + context),
                        **fits,
                    )
                )
            aggregate = local_thickness(
                runtime,
                cloud,
                BilateralThicknessParameters.model_validate(
                    dict(
                        item_id=f"{label}-bilateral",
                        frame_id=FRAME,
                        length_unit="mm",
                        core=roi(f"{label}-core", x0 + margin, x1 - margin, lo, hi),
                        local_sampling=dict(kind="core"),
                        windows=windows,
                        side_quality_policy=old.side_quality_policy,
                    )
                ),
                cancel=lambda: None,
            )
            assert aggregate.core.point_count == core.point_count
            assert aggregate.diagnostic_count == core.point_count
            assert aggregate.diagnostic_median == pytest.approx(median, abs=1e-12)
            assert sum(w.target_count for w in aggregate.windows) == core.point_count
            assert sum(w.counts.failed for w in aggregate.windows) == failed
            assert aggregate.valid == (
                not failed and all(w.side_quality.usable for w in aggregate.windows)
            )
            # 同一完整文件的两类取样对照：局部样本完整保留，核心独立选取。
            # 这是独立回归ROI，不修改四条交付配方的原始完整核心。
            separated_data = aggregate.parameters.model_dump(mode="json")
            separated_data["local_sampling"] = dict(
                kind="region", region=separated_data["core"]
            )
            core_end = (lo + hi) / 2 - 0.005
            separated_data["core"] = roi(
                f"{label}-test-core", x0 + margin, x1 - margin, lo, core_end
            )
            separated = local_thickness(
                runtime,
                cloud,
                BilateralThicknessParameters.model_validate(separated_data),
                cancel=lambda: None,
            )
            core_mask = ((expected // 9000) * 0.01).astype(np.float32) <= core_end
            assert separated.core.point_count == np.count_nonzero(core_mask)
            assert separated.diagnostic_median == pytest.approx(
                np.median(distances_by_source[core_mask]), abs=1e-12
            )
            assert separated.windows[1].target_count == 0
            assert separated.local_sampling.core.point_count == core.point_count
            assert [
                w.diagnostic_median for w in separated.local_sampling.windows
            ] == pytest.approx(
                [w.diagnostic_median for w in aggregate.windows], abs=1e-12
            )
            split_evidence, _ = serialize_thickness(
                runtime, cloud, separated, cancel=lambda: None
            )
            assert (
                MeasurementEvidence3d.model_validate_json(
                    split_evidence.model_dump_json()
                )
                == split_evidence
            )
            evidence, live_features = serialize_thickness(
                runtime, cloud, aggregate, cancel=lambda: None
            )
            saved = tmp_path / f"{case}-thickness.json"
            saved.write_text(evidence.model_dump_json(), encoding="utf-8")
            restored = MeasurementEvidence3d.model_validate_json(
                saved.read_text(encoding="utf-8")
            )
            assert restored == evidence
            displayed = attach_measurements(
                cloud,
                {"state": "ready"},
                {"evidence": [restored]},
                policy=preview_policy(max_body_bytes=2 * 1024**2),
                cancel=lambda: None,
            )
            assert displayed["measurements"] == evidence.model_dump(mode="json")
            assert restored.items[0].diagnostic_count == core.point_count
            midpoint = (lo + hi) / 2
            seams = check_bilateral_thickness_seams(
                runtime,
                cloud,
                restored,
                [live_features],
                (
                    source_config := ThicknessContourSource.model_validate(
                        dict(
                            thickness_item_id=aggregate.parameters.item_id,
                            frame_id=FRAME,
                            length_unit="mm",
                            direction=[0, 0, 1],
                            seams=[
                                dict(
                                    seam_id=f"{label}-representative-seam",
                                    left_window_id=windows[0]["window_id"],
                                    right_window_id=windows[1]["window_id"],
                                    region=roi(
                                        f"{label}-check",
                                        x0 + margin,
                                        x1 - margin,
                                        midpoint - 0.25,
                                        midpoint + 0.25,
                                    ),
                                    max_datum_difference=0.03,
                                    max_half_height_difference=0.03,
                                )
                            ],
                        )
                    )
                ),
                cancel=lambda: None,
            )
            seam = seams[0]
            if aggregate.valid:
                assert seam.valid and seam.support_count == seam.comparable_count
                assert seam.left_count > 0 and seam.right_count > 0
                assert seam.datum_difference < 1e-12
            else:
                assert (
                    seam.reason == "invalid_thickness_source"
                    and seam.comparable_count == 0
                )
            half_diagnostic = None
            window_diagnostic = None
            if case == "J3":
                # 一个完整代表窗的纸面到胶条侧壁，不缩成核心顶面或抽点。
                outline, _ = crop_roi(
                    runtime,
                    cloud,
                    CropCloudParameters.model_validate(
                        roi("J3-half-outline", x0 - 1, x1 + 1, lo, midpoint)
                    ),
                    cancel=lambda: None,
                )
                with runtime.borrow(outline) as view:
                    actual = np.concatenate(
                        [
                            view.chunk(start, min(outline.point_count, start + 4096))[
                                "positions"
                            ]
                            for start in range(0, outline.point_count, 4096)
                        ]
                    )
                    original_rows = np.concatenate(
                        [
                            view.source_indices(
                                start, min(outline.point_count, start + 4096)
                            )
                            for start in range(0, outline.point_count, 4096)
                        ]
                    ).reshape(-1)
                surface_config = boundary_parameters(label)
                surface = build_surface(
                    actual,
                    origin=[0, 0, 0],
                    rotation=IDENTITY,
                    **surface_config.surface.model_dump(),
                    max_working_bytes=runtime.policy.max_working_bytes,
                    cancel=lambda: None,
                )
                assert surface.reason is None
                half = intersect_bilateral_half_surface(
                    runtime,
                    [live_features],
                    aggregate.parameters.windows[0].datum,
                    actual,
                    surface.faces,
                    observation_id=cloud.observation_id,
                    half_height=aggregate.windows[0].value * 0.5,
                    numeric_tolerance=1e-7,
                    max_half_height_residual=0.03,
                    max_working_bytes=runtime.policy.max_working_bytes,
                    cancel=lambda: None,
                )
                assert half.section.reason in (None, "half_height_residual_exceeded"), (
                    half
                )
                assert half.checked_count == half.candidate_count > 0
                if half.section.reason is None:
                    np.testing.assert_allclose(
                        half.section.positions,
                        (
                            actual[half.section.source_vertices]
                            * half.section.weights[..., None]
                        ).sum(axis=1),
                        atol=1e-12,
                    )
                assert (
                    max(
                        original_rows[half.residual_source_vertices[0]],
                        original_rows[half.residual_source_vertices[1]],
                    )
                    < 179550000
                )
                half_diagnostic = dict(
                    input_count=len(actual),
                    face_count=len(surface.faces),
                    candidate_count=half.candidate_count,
                    checked_count=half.checked_count,
                    max_residual=half.max_half_height_residual,
                    reason=half.section.reason,
                    residual_original_rows=original_rows[
                        list(half.residual_source_vertices)
                    ].tolist(),
                )
                # 同一完整代表区域扩展到两窗；不把两窗根差异作为可填补缺口。
                outline, _ = crop_roi(
                    runtime,
                    cloud,
                    CropCloudParameters.model_validate(
                        roi("J3-windows-outline", x0 - 1, x1 + 1, lo, hi)
                    ),
                    cancel=lambda: None,
                )
                with runtime.borrow(outline) as view:
                    actual = np.concatenate(
                        [
                            view.chunk(start, min(outline.point_count, start + 4096))[
                                "positions"
                            ]
                            for start in range(0, outline.point_count, 4096)
                        ]
                    )
                    original_rows = np.concatenate(
                        [
                            view.source_indices(
                                start, min(outline.point_count, start + 4096)
                            )
                            for start in range(0, outline.point_count, 4096)
                        ]
                    ).reshape(-1)
                surface = build_surface(
                    actual,
                    origin=[0, 0, 0],
                    rotation=IDENTITY,
                    **surface_config.surface.model_dump(),
                    max_working_bytes=runtime.policy.max_working_bytes,
                    cancel=lambda: None,
                )
                assert surface.reason is None
                joined = intersect_bilateral_thickness_surface(
                    runtime,
                    [live_features],
                    restored.items[0],
                    actual,
                    surface.faces,
                    observation_id=cloud.observation_id,
                    numeric_tolerance=1e-7,
                    max_half_height_residual=0.03,
                    max_working_bytes=runtime.policy.max_working_bytes,
                    cancel=lambda: None,
                )
                assert all(w.executed and w.reason is None for w in joined.windows)
                assert joined.result.section.reason is None
                section = joined.result.section
                np.testing.assert_allclose(
                    section.positions,
                    (actual[section.source_vertices] * section.weights[..., None]).sum(
                        axis=1
                    ),
                    atol=1e-12,
                )
                assert set(joined.result.window_indices) == {0, 1}
                window_diagnostic = dict(
                    input_count=len(actual),
                    face_count=len(surface.faces),
                    point_count=len(section.positions),
                    edge_count=len(section.edges),
                    candidate_edge_count=joined.result.candidate_edge_count,
                    unjoined_edge_count=joined.result.unjoined_edge_count,
                    windows=[
                        dict(
                            window_id=w.window_id,
                            half_height=w.half_height,
                            candidate_count=w.candidate_count,
                            checked_count=w.checked_count,
                            max_residual=w.max_half_height_residual,
                            residual_original_rows=original_rows[
                                list(w.residual_source_vertices)
                            ].tolist(),
                            residual_weights=w.residual_weights,
                        )
                        for w in joined.windows
                    ],
                )
                from amvar_node_sdk.cloud.contracts.boundary3d import (
                    ExtractBoundaryParameters,
                )
                from custom_nodes.metrology3d_nodes.shared.boundary_runtime import (
                    extract_boundary,
                )
                from custom_nodes.metrology3d_nodes.shared.geometry_preview import (
                    attach_geometry,
                )

                settings = ExtractBoundaryParameters.model_validate(
                    {
                        **surface_config.model_dump(),
                        "region": roi("J3-public-outline", x0 - 1, x1 + 1, lo, hi),
                        "method": dict(
                            kind="local-half-height",
                            numeric_tolerance=1e-7,
                            source={
                                **source_config.model_dump(),
                                "scalar": {"max_half_height_residual": 0.03},
                            },
                        ),
                    }
                )
                public = extract_boundary(
                    runtime,
                    cloud,
                    settings,
                    thickness_evidence=restored,
                    thickness_features=[live_features],
                    cancel=lambda: None,
                )
                feature = public.items[0]
                contour = feature.method.resolution.thickness
                assert (
                    contour.intersection is not None
                    and contour.intersection.reason is None
                )
                assert [c.candidate_count for c in contour.intersection.windows] == [
                    383,
                    421,
                ]
                assert contour.intersection.unjoined_edge_count == 5
                assert (
                    Features3d.model_validate_json(public.model_dump_json()) == public
                )
                displayed = attach_geometry(
                    runtime,
                    cloud,
                    {
                        "state": "ready",
                        "spatial": {"frame_id": FRAME, "length_unit": "mm"},
                        "observation_id": cloud.observation_id,
                    },
                    {"features": [public]},
                    policy=preview_policy(
                        max_points=2000,
                        max_body_bytes=2 * 1024**2,
                        max_working_bytes=2 * 1024**2,
                    ),
                    cancel=lambda: None,
                )
                window_diagnostic["public_boundary_valid"] = feature.valid
                window_diagnostic["public_boundary_reason"] = feature.reason
                saved_contour = tmp_path / "J3-half-contour.json"
                saved_contour.write_text(contour.model_dump_json(), encoding="utf-8")
                assert (
                    type(contour).model_validate_json(
                        saved_contour.read_text(encoding="utf-8")
                    )
                    == contour
                )
                if output := os.environ.get("AMVISION_BILATERAL_DISPLAY_DIR"):
                    output_path = Path(output)
                    output_path.mkdir(parents=True, exist_ok=True)
                    (output_path / "real.json").write_text(
                        json.dumps({"payload": displayed}), encoding="utf-8"
                    )
                joined = section = None
                actual = original_rows = surface = half = None
            with runtime.borrow(aggregate.core) as view:
                for start in range(0, core.point_count, 4096):
                    stop = min(core.point_count, start + 4096)
                    np.testing.assert_array_equal(
                        view.source_indices(start, stop), expected[start:stop]
                    )
            diagnostics[case] = dict(
                support_context=context,
                target_count=core.point_count,
                failed_count=failed,
                first_failed_source_index=first_failed,
                diagnostic_median=median,
                value=median if not failed else None,
                valid=not failed,
                side_counts=[p.support.point_count for p in planes],
                failed_anchors=list(anchor_failures.values()),
                aggregate_valid=aggregate.valid,
                aggregate_value=aggregate.value,
                window_counts=[w.target_count for w in aggregate.windows],
                window_side_quality=[w.side_quality.usable for w in aggregate.windows],
                seam=seam.model_dump(mode="json"),
                half_section=half_diagnostic,
                window_sections=window_diagnostic,
            )
            if context:
                assert core.point_count == diagnostics[label]["target_count"]
                assert failed == 0, diagnostics[case]
        (tmp_path / "bilateral-diagnostic.json").write_text(
            json.dumps(diagnostics, indent=2), encoding="utf-8"
        )
        print(json.dumps(diagnostics), flush=True)
        assert set(diagnostics) == {*OBJECTS, "J1-context", "J2-context"}
    finally:
        block = source = result = check = checks = None
        if raw is not None:
            raw._mmap.close()
        assert not scope.close() and runtime.budget.used == 0
    assert (path.stat().st_size, path.stat().st_mtime_ns) == (
        before.st_size,
        before.st_mtime_ns,
    )
