"""From an order to its plan without linking anything by hand: groups → projects → slices → plates
(spec drukarmy-prepare, «Приймання»). Everything is asked through the doors the order's page uses."""

from __future__ import annotations

import hashlib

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


async def test_split_an_imported_stl_into_a_kit_and_separate_plates(bench: Bench):  # noqa: F811
    import trimesh
    from platenest.bambu3mf import read_project

    shop = bench.shop
    maker = await shop.person("maker")
    file = await bench.mesh("assembly.stl", join=False)
    body = trimesh.creation.box((40, 26, 10)).apply_translation((0, 0, 5))
    lid = trimesh.creation.box((24, 15, 5)).apply_translation((48, 0, 2.5))
    raw = (body + lid).export(file_type="stl")
    (bench.root / file.file_path).write_bytes(raw)
    file.file_size, file.file_hash = len(raw), hashlib.sha256(raw).hexdigest()
    source = await shop.theirs("assembly.stl", shop.body, FINE)
    await shop.copy(source, maker, file)
    take = await shop.taken(maker, [(source, 1)])
    (before,) = await groups_of(bench, shop.order.id)
    assert [(p["name"], p["per"]) for p in before["parts"]] == [("body", 1)]

    path = f"{API}/library/files/{file.id}/stl-components"
    preview = await bench.client.get(path)
    assert preview.status_code == 200, preview.text
    assert [p["size"] for p in preview.json()["components"]] == [[40, 26, 10], [24, 15, 5]]
    confirmed = await bench.client.post(
        f"{path}/order",
        json={
            "sha256": preview.json()["sha256"],
            "project_id": shop.order.id,
            "line_id": shop.line.id,
            "product_id": shop.product.id,
            "part_id": shop.body.id,
            "names": ["Case", "Short cover"],
        },
    )
    assert confirmed.status_code == 200, confirmed.text
    (group,) = await groups_of(bench, shop.order.id)
    assert [(p["name"], p["per"], p["left"]) for p in group["parts"]] == [
        ("Case", 1, 10),
        ("Short cover", 1, 10),
    ]
    project = await assembled(bench, group, 1)
    data = (bench.root / project.file_path).read_bytes()
    packed = read_project(data)
    assert [obj.name for obj in packed.objects] == ["Case", "Short cover"]
    assert sorted(instance.plate for instance in packed.instances) == [0, 1]
    relaid = await bench.relayout(project.id, 2)
    (file_again,) = await bench.made(relaid)
    updated = read_project((bench.root / file_again.file_path).read_bytes())
    assert sorted(instance.plate for instance in updated.instances) == [0, 1]
    assert take.asked == take.reserved == 10
    assert (bench.root / file.file_path).read_bytes() == raw
