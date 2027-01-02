"""From an order to its plan without linking anything by hand: groups → projects → slices → plates
(spec drukarmy-prepare, «Приймання»). Everything is asked through the doors the order's page uses."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from backend.tests.integration.assembly_bench import Bench, bench, joined  # noqa: F401
from backend.tests.integration.order_shop import shop, storage  # noqa: F401
from backend.tests.integration.test_library_assembly_api import API, _finish
from backend.tests.integration.test_slice_reports_the_whole_weight_3764 import sessions  # noqa: F401
from backend.tests.integration.test_sliced_joins_project_products import slices  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.usefixtures("sessions")]

ROUGH = {"layer_height": 0.3, "wall_loops": 3, "infill_percent": 15}
FINE = {"layer_height": 0.2, "wall_loops": 4, "infill_percent": 100}


async def groups_of(bench: Bench, order_id: int) -> list[dict]:  # noqa: F811
    answer = await bench.client.get(f"{API}/projects/{order_id}/print-groups")
    assert answer.status_code == 200, answer.text
    (line,) = answer.json()["lines"]
    return line["groups"]


async def assembled(bench: Bench, group: dict, kits: int):  # noqa: F811
    """What the window of the group sends, untouched but for the kits; the project it made."""
    body = {
        "parts": [
            {
                "file_id": file["library_file_id"],
                "part_id": part["part_id"],
                "quantity": file["count"] * kits,
                **({"component": file["component"]} if file.get("component") else {}),
            }
            for part in group["parts"]
            for file in part["files"]
        ],
        "targets": [bench.target()],
        "layout": {},
        "name": "Рукоятка",
        "product_id": bench.shop.product.id,
    }
    result = (await _finish(bench.client, await bench.client.post(f"{API}/library/assemble", json=body)))["result"]
    assert (result["outcome"], joined(result)) == ("ok", ["joined"])
    (made,) = await bench.made(result)
    return made


async def prepared(bench: Bench, slices, order_id: int, kits: int) -> list[str]:  # noqa: F811
    """Every group of the order assembled and sliced, one after another; the states it went through."""
    went = [group["state"] for group in await groups_of(bench, order_id)]
    for place in range(len(went)):
        group = (await groups_of(bench, order_id))[place]
        project = await assembled(bench, group, kits)
        went.append((await groups_of(bench, order_id))[place]["state"])
        objects = [name for name, count in project.file_metadata["assembly_objects"].items() for _ in range(count)]
        said = await slices(project, objects)
        assert said.not_joined is False
        went.append((await groups_of(bench, order_id))[place]["state"])
    return went


async def test_a_take_of_two_settings(bench: Bench, slices):  # noqa: F811
    shop = bench.shop  # noqa: F811
    maker = await shop.person("maker")
    # The library calls one of them otherwise than PrintArmy does, and nothing links it to the product.
    body, lid = await bench.mesh("мій корпус (2).stl", join=False), await bench.mesh("lid.stl", join=False)
    rough, fine = await shop.theirs("body.stl", shop.body, ROUGH), await shop.theirs("lid.stl", shop.lid, FINE)
    await shop.copy(rough, maker, body), await shop.copy(fine, maker, lid)
    await shop.taken(maker, [(rough, 1), (fine, 1)])
    before = await shop.plan()
    assert (before.unsatisfiable, before.rows) == ([shop.body.id, shop.lid.id], [])

    assert [group["params"]["layer_height"] for group in await groups_of(bench, shop.order.id)] == [0.3, 0.2]
    went = await prepared(bench, slices, shop.order.id, 5)
    assert went == ["no_plate", "no_plate", "assembled", "sliced", "assembled", "sliced"]

    plan = await shop.plan()
    assert (plan.unsatisfiable, plan.surplus_after, plan.not_sliced) == ([], {}, []), "the project waits for nobody"
    assert [row.count for row in plan.rows] == [2, 2], "ten of each, five on a plate"
    assert await shop.parts() == ["body", "lid"], "no part is made of what the product knows"

    # The same variant taken once more: there is nothing to assemble.
    order, line = await shop.order_of(shop.product, 3)
    await shop.taken(maker, [(rough, 1), (fine, 1)], line)
    assert [group["state"] for group in await groups_of(bench, order.id)] == ["sliced", "sliced"]


async def test_an_ordinary_product_with_models_outside_its_folder(bench: Bench, slices):  # noqa: F811
    shop = bench.shop  # noqa: F811
    elsewhere = await shop.folder("деінде")
    await bench.mesh("body.stl", folder=elsewhere), await bench.mesh("lid.stl", folder=elsewhere)
    (group,) = await groups_of(bench, shop.order.id)
    assert group["params"] is None and [part["left"] for part in group["parts"]] == [10, 10]
    assert await prepared(bench, slices, shop.order.id, 2) == ["no_plate", "assembled", "sliced"]
    plan = await shop.plan()
    assert plan.unsatisfiable == [] and [row.count for row in plan.rows] == [5]
    assert await shop.parts() == ["body", "lid"]


async def replace_stl(bench: Bench, file, count: int, width: int = 10):  # noqa: F811
    import trimesh

    shapes = [trimesh.creation.box((width + i, 10, 6)).apply_translation((40 * i, 0, 3)) for i in range(count)]
    raw = trimesh.util.concatenate(shapes).export(file_type="stl")
    (bench.root / file.file_path).write_bytes(raw)
    file.file_size, file.file_hash = len(raw), hashlib.sha256(raw).hexdigest()
    await bench.shop.db.commit()


async def split_body(bench: Bench, *, linked=True):  # noqa: F811
    shop = bench.shop
    file = await bench.mesh("body.stl", join=linked)
    await replace_stl(bench, file, 2)
    if not linked:
        maker = await shop.person("maker")
        source = await shop.theirs("body.stl", shop.body, FINE)
        await shop.copy(source, maker, file)
        await shop.taken(maker, [(source, 1)])
    path = f"{API}/library/files/{file.id}/stl-components/order"
    body = {
        "sha256": file.file_hash,
        "project_id": shop.order.id,
        "line_id": shop.line.id,
        "product_id": shop.product.id,
        "part_id": shop.body.id,
        "names": ["Case", "Cap"],
    }
    answer = await bench.client.post(path, json=body)
    assert answer.status_code == 200, answer.text
    return file, path, body, answer.json()["part_ids"]


@pytest.mark.parametrize("count", [1, 3])
async def test_changed_solid_count_can_return_to_whole_and_split_again(bench: Bench, count):  # noqa: F811
    from backend.app.services import line_counts

    shop = bench.shop
    file, path, body, ids = await split_body(bench, linked=False)
    # Neither solid still has the original count. Restoring must use the recorded one.
    await shop.db.refresh(shop.line)
    edits = {shop.line: {ids[0]: 3, ids[1]: 2}}
    await line_counts.lock(shop.db, edits)
    await line_counts.write(shop.db, edits, actor=None)
    await shop.db.commit()
    await replace_stl(bench, file, count)
    restore = {
        **body,
        "part_id": ids[0],
        "sha256": file.file_hash,
        "previous_sha256": body["sha256"],
        "restore_whole": True,
        "names": [],
    }
    assert (await bench.client.post(path + "?check_only=true", json=restore)).status_code == 200
    assert len([p for g in await groups_of(bench, shop.order.id) for p in g["parts"]]) == 2
    answer = await bench.client.post(path, json=restore)
    assert answer.status_code == 200 and answer.json()["part_ids"] == [], answer.text
    await shop.db.refresh(shop.line)
    assert not shop.line.stl_splits
    (whole,) = [p for g in await groups_of(bench, shop.order.id) for p in g["parts"]]
    assert (whole["part_id"], whole["per"]) == (shop.body.id, 1)
    (model,) = whole["files"]
    assert model["suggested_split_names"] and model["split_names"] == {"0": "Case", "1": "Cap"}
    if count == 3:
        names = [*model["split_names"].values(), "Handle"]
        answer = await bench.client.post(path, json={**body, "sha256": file.file_hash, "names": names})
        assert answer.status_code == 200, answer.text
        assert answer.json()["part_ids"][:2] == ids and len(answer.json()["part_ids"]) == 3


async def test_duplicate_keeps_its_own_split_after_replacement(bench: Bench):  # noqa: F811
    file, path, body, ids = await split_body(bench)
    copied = await bench.client.post(f"{API}/projects/{body['project_id']}/duplicate", json={})
    assert copied.status_code == 200, copied.text
    order = copied.json()
    await replace_stl(bench, file, 2, 15)
    parts = [p for g in await groups_of(bench, order["id"]) for p in g["parts"]]
    assert {p["part_id"] for p in parts if p["files"][0]["problem"] == "split_outdated"} == set(ids)
    answer = await bench.client.post(
        path,
        json={
            **body,
            "part_id": ids[0],
            "previous_sha256": body["sha256"],
            "sha256": file.file_hash,
            "project_id": order["id"],
            "line_id": order["lines"][0]["id"],
        },
    )
    assert answer.status_code == 200 and answer.json()["part_ids"] == ids, answer.text
    assert (await groups_of(bench, body["project_id"]))[0]["parts"][0]["files"][0]["problem"] == "split_outdated"


@pytest.mark.parametrize("other_copy", [False, True])
async def test_new_order_accepts_the_proposed_names_of_an_earlier_version(bench: Bench, other_copy):  # noqa: F811
    from backend.app.models.drukarmy import DrukArmyProductFile

    shop = bench.shop
    file, path, body, ids = await split_body(bench, linked=not other_copy)
    changed = await bench.client.patch(
        f"{API}/products/{shop.product.id}/parts/{ids[1]}", json={"print_params": {"wall_loops": 7}}
    )
    assert changed.status_code == 200
    if other_copy:
        await shop.db.refresh(shop.line)
        source_id = shop.line.stl_splits[str(file.id)]["drukarmy_file"]
        source = await shop.db.get(DrukArmyProductFile, source_id)
        person = await shop.person("another")
        file = await bench.mesh("copy.stl", join=False)
        await shop.copy(source, person, file)
        path = f"{API}/library/files/{file.id}/stl-components/order"
    await replace_stl(bench, file, 2, 15)
    order, line = await shop.order_of(shop.product, 3)
    if other_copy:
        await shop.taken(person, [(source, 1)], line)
    await shop.db.commit()
    (whole,) = [p for g in await groups_of(bench, order.id) for p in g["parts"]]
    (model,) = whole["files"]
    assert model["library_file_id"] == file.id
    assert model["suggested_split_names"] and model["split_names"] == {"0": "Case", "1": "Cap"}
    request = {
        **body,
        "sha256": file.file_hash,
        "project_id": order.id,
        "line_id": line.id,
        "names": list(model["split_names"].values()),
    }
    refused = await bench.client.post(path, json={**request, "names": ["Case", "lid"]})
    assert refused.status_code == 409 and refused.json()["detail"]["error"] == "name_taken"
    answer = await bench.client.post(path, json=request)
    assert answer.status_code == 200 and answer.json()["part_ids"] == ids, answer.text
    assert any(g["params"] and g["params"]["wall_loops"] == 7 for g in await groups_of(bench, order.id))


@pytest.mark.parametrize("products", [False, True])
async def test_split_tracks_parts_through_a_merge(bench: Bench, products):  # noqa: F811
    from backend.tests.integration.test_drukarmy_known_product import part
    from backend.tests.integration.test_product_merge import merge, product

    shop = bench.shop
    file, _, body, ids = await split_body(bench)
    original = shop.body.id
    if products:
        target = await product(shop.db, "Target")
        original = (await part(shop.db, target, "body.stl")).id
        expected = [(await part(shop.db, target, name, qty=0)).id for name in body["names"]]
        await shop.db.commit()
        await merge(shop.db, target.id, shop.product.id)
        await shop.db.commit()
    else:
        path = f"{API}/products/{shop.product.id}/parts"
        refused = await bench.client.post(f"{path}/{ids[1]}/merge", json={"source_part_id": ids[0]})
        assert refused.status_code == 409 and "same split STL" in refused.text
        target = await shop.part("Shell", "shell", per=0)
        expected = [target.id, ids[1]]
        await shop.db.commit()
        answer = await bench.client.post(f"{path}/{target.id}/merge", json={"source_part_id": ids[0]})
        assert answer.status_code == 200, answer.text
    await replace_stl(bench, file, 2, 15)
    await shop.db.refresh(shop.line)
    saved = shop.line.stl_splits[str(file.id)]
    assert saved["original"] == original and saved["parts"] == expected
    parts = [p for g in await groups_of(bench, shop.order.id) for p in g["parts"]]
    assert {p["part_id"] for p in parts if p["files"][0]["problem"] == "split_outdated"} == set(expected)


@pytest.mark.parametrize("printed_already", [True, False])
async def test_rebind_preserves_completed_print_queue_and_plates(bench: Bench, printer_factory, printed_already):  # noqa: F811
    from backend.app.models.print_queue import PrintQueueItem
    from backend.app.services.printer_queues import ensure_printer_queue
    from backend.tests.integration.test_order_print_groups import printed

    shop = bench.shop
    file, path, body, ids = await split_body(bench)
    if printed_already:
        await printed(shop, {"case": 1, "cap": 1})
    plate = await shop.sliced({"Case": 2, "Cap": 2})
    printer = await printer_factory()
    await ensure_printer_queue(shop.db, printer.id)
    shop.db.add(
        PrintQueueItem(
            queue_id=printer.id,
            library_file_id=plate.id,
            plate_id=1,
            project_id=shop.order.id,
            project_line_id=shop.line.id,
            status="pending",
        )
    )
    await shop.db.commit()
    await replace_stl(bench, file, 2, 15)
    before = await groups_of(bench, shop.order.id)
    request = {**body, "part_id": ids[0], "previous_sha256": body["sha256"], "sha256": file.file_hash}
    refused = await bench.client.post(path, json={**request, "restore_whole": True, "names": []})
    assert refused.status_code == 409 and refused.json()["detail"]["error"] == (
        "order_printed" if printed_already else "order_queued"
    )
    refused = await bench.client.post(path, json={**request, "names": ["Case", "Other"]})
    assert refused.status_code == 409
    answer = await bench.client.post(path, json=request)
    assert answer.status_code == 200 and answer.json()["part_ids"] == ids, answer.text
    after = await groups_of(bench, shop.order.id)
    for groups in (before, after):
        assert {p["part_id"]: (p["per"], p["left"]) for g in groups for p in g["parts"]} == dict.fromkeys(
            ids, (1, 7 if printed_already else 8)
        )
        plates = [p for g in groups for p in g["plates"]]
        assert plates and all(p["outdated"] for p in plates)


async def test_stock_blocks_restoration_but_allows_rebinding(bench: Bench):  # noqa: F811
    from backend.app.services import finished_stock, product_gate

    shop = bench.shop
    file, path, body, ids = await split_body(bench)
    await shop.db.refresh(shop.line)
    await product_gate.product_gate(shop.db, [shop.product.id])
    await finished_stock.produce_for_line(shop.db, shop.line, 2)
    await shop.db.commit()
    await replace_stl(bench, file, 2, 15)
    request = {**body, "part_id": ids[0], "previous_sha256": body["sha256"], "sha256": file.file_hash}
    for suffix in ("?check_only=true", ""):
        refused = await bench.client.post(path + suffix, json={**request, "restore_whole": True, "names": []})
        assert refused.status_code == 409 and refused.json()["detail"]["error"] == "stock_moved", refused.text
    answer = await bench.client.post(path, json=request)
    assert answer.status_code == 200 and answer.json()["part_ids"] == ids, answer.text


async def test_other_order_can_confirm_reversed_solid_indexes(bench: Bench):  # noqa: F811
    shop = bench.shop
    file, path, body, ids = await split_body(bench)
    await replace_stl(bench, file, 2, 15)
    other, line = await shop.order_of(shop.product, 3)
    await shop.db.commit()
    swapped = {**body, "sha256": file.file_hash, "names": ["Cap", "Case"]}
    answer = await bench.client.post(path, json={**swapped, "project_id": other.id, "line_id": line.id})
    assert answer.status_code == 200 and answer.json()["part_ids"] == ids[::-1], answer.text
    parts = [p for g in await groups_of(bench, shop.order.id) for p in g["parts"]]
    assert len(parts) == 2
    for part in parts:
        assert part["files"][0]["split_names"] == {"0": "Cap", "1": "Case"}
    answer = await bench.client.post(path, json={**swapped, "part_id": ids[0], "previous_sha256": body["sha256"]})
    assert answer.status_code == 200 and answer.json()["part_ids"] == ids[::-1], answer.text


async def test_deleting_the_original_drops_its_split_references(bench: Bench):  # noqa: F811
    shop = bench.shop
    await split_body(bench)
    deleted = await bench.client.delete(f"{API}/products/{shop.product.id}/parts/{shop.body.id}")
    assert deleted.status_code == 200, deleted.text
    await shop.db.refresh(shop.line)
    assert not shop.line.stl_splits


async def test_split_an_imported_stl_into_a_kit_and_separate_plates(bench: Bench, monkeypatch):  # noqa: F811
    import trimesh
    from platenest.bambu3mf import read_project

    from backend.app.api.routes import library_assembly
    from backend.app.services.assembly import job

    shop = bench.shop
    maker = await shop.person("maker")
    defaults = json.loads(
        (Path(__file__).resolve().parents[3] / "frontend/src/__tests__/fixtures/stlSplitNames.json").read_text("utf-8")
    )
    file = await bench.mesh(defaults["filename"], join=False)
    body = trimesh.creation.box((40, 26, 10)).apply_translation((0, 0, 5))
    lid = trimesh.creation.box((24, 15, 5)).apply_translation((48, 0, 2.5))
    raw = (body + lid).export(file_type="stl")
    (bench.root / file.file_path).write_bytes(raw)
    file.file_size, file.file_hash = len(raw), hashlib.sha256(raw).hexdigest()
    source = await shop.theirs(defaults["filename"], shop.body, FINE)
    await shop.copy(source, maker, file)
    take = await shop.taken(maker, [(source, 1)])
    (before,) = await groups_of(bench, shop.order.id)
    assert [(p["name"], p["per"]) for p in before["parts"]] == [("body", 1)]

    path = f"{API}/library/files/{file.id}/stl-components"
    runs = []
    assembly = job.run_assembly

    async def count_inspections(*args, **kwargs):
        if kwargs.get("job_id") == 0:
            runs.append(1)
        return await assembly(*args, **kwargs)

    monkeypatch.setattr(job, "run_assembly", count_inspections)
    monkeypatch.setattr(library_assembly, "_AUTO_STL_BYTES", 1)
    skipped = await bench.client.get(f"{path}?automatic=true")
    assert skipped.status_code == 200 and skipped.json() is None
    assert not runs
    preview = await bench.client.get(path)
    assert preview.status_code == 200, preview.text
    assert preview.json()["separate"]
    assert [p["size"] for p in preview.json()["components"]] == [[40, 26, 10], [24, 15, 5]]
    assert (await bench.client.get(path)).json() == preview.json()
    assert len(runs) == 1
    request = {
        "sha256": preview.json()["sha256"],
        "project_id": shop.order.id,
        "line_id": shop.line.id,
        "product_id": shop.product.id,
        "part_id": shop.body.id,
        "names": defaults["names"],
    }
    check = await bench.client.post(f"{path}/order?check_only=true", json=request)
    assert check.status_code == 200 and check.json() is None
    (still_before,) = await groups_of(bench, shop.order.id)
    assert still_before == before
    for names, code in [
        (["Case 1", "Case 2"], "name_folds"),
        (["/invalid", "Cap"], "name_invalid"),
        (["lid", "Cap"], "name_taken"),
    ]:
        refused = await bench.client.post(f"{path}/order?check_only=true", json={**request, "names": names})
        assert refused.status_code == 409, refused.text
        detail = refused.json()["detail"]
        assert (detail["error"], detail["component"]) == (code, 0)
    confirmed = await bench.client.post(f"{path}/order", json=request)
    assert confirmed.status_code == 200, confirmed.text
    (group,) = await groups_of(bench, shop.order.id)
    assert [(p["name"], p["per"], p["left"]) for p in group["parts"]] == [(name, 1, 10) for name in defaults["names"]]
    project = await assembled(bench, group, 1)
    data = (bench.root / project.file_path).read_bytes()
    packed = read_project(data)
    assert [obj.name for obj in packed.objects] == defaults["names"]
    assert sorted(instance.plate for instance in packed.instances) == [0, 1]
    relaid = await bench.relayout(project.id, 2)
    (file_again,) = await bench.made(relaid)
    updated = read_project((bench.root / file_again.file_path).read_bytes())
    assert sorted(instance.plate for instance in updated.instances) == [0, 1]
    assert take.asked == take.reserved == 10
    assert (bench.root / file.file_path).read_bytes() == raw

    part_ids = confirmed.json()["part_ids"]
    part_path = f"{API}/products/{shop.product.id}/parts/{part_ids[1]}"
    for aliases in ({"aliases": []}, {"aliases": [], "aliases_seen": ["part 2 · b"]}):
        changed = await bench.client.patch(part_path, json=aliases)
        assert changed.status_code == 200, changed.text
        assert all(not key.startswith("bd-shell-") for key in changed.json()["aliases"])
    alias = f"bd-shell-{file.file_hash}-1.stl"
    removed = await bench.client.delete(f"{part_path}/aliases", params={"name_key": alias})
    assert removed.status_code == 422
    renamed = await bench.client.patch(part_path, json={"name": alias})
    assert renamed.status_code == 422
    changed = await bench.client.patch(part_path, json={"print_params": {"wall_loops": 7}})
    assert changed.status_code == 200, changed.text
    source.params = {**FINE, "wall_loops": 5}
    await shop.db.commit()
    order, line = await shop.order_of(shop.product, 3)
    await shop.taken(maker, [(source, 1)], line)
    repeated = await bench.client.post(
        f"{path}/order",
        json={
            **request,
            "project_id": order.id,
            "line_id": line.id,
            "names": [None, None],
        },
    )
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["part_ids"] == part_ids
    assert {g["params"]["wall_loops"] for g in await groups_of(bench, order.id)} == {5, 7}

    # A new byte stream first shows as outdated on both orders, even though the former model still has plates.
    new_raw = (body + lid.copy().apply_translation((4, 0, 0))).export(file_type="stl")
    (bench.root / file.file_path).write_bytes(new_raw)
    file.file_hash = hashlib.sha256(new_raw).hexdigest()
    await shop.db.commit()
    for project_id in (shop.order.id, order.id):
        old_parts = [part for g in await groups_of(bench, project_id) for part in g["parts"]]
        assert {p["part_id"] for p in old_parts} == set(part_ids)
        for part in old_parts:
            (model,) = part["files"]
            assert model["problem"] == "split_outdated" and model["library_file_id"] == file.id
            assert list(model["split_names"].values()) == defaults["names"]
            assert model["component"] is None
    rebound = await bench.client.post(
        f"{path}/order",
        json={
            **request,
            "sha256": file.file_hash,
            "previous_sha256": request["sha256"],
            "part_id": part_ids[0],
        },
    )
    assert rebound.status_code == 200, rebound.text
    assert rebound.json()["part_ids"] == part_ids
    assert all(
        p["per"] == 1 and p["files"][0]["component"]["sha256"] == file.file_hash
        for g in await groups_of(bench, shop.order.id)
        for p in g["parts"]
    )
    assert all(
        p["files"][0]["problem"] == "split_outdated" for g in await groups_of(bench, order.id) for p in g["parts"]
    )
