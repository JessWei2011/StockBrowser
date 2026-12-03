import pytest
import asyncio
from pathlib import Path
from backend.app.settings import settings
from backend.app.repositories import db

@pytest.mark.asyncio
async def test_watchlist_db_crud(tmp_path):
    settings.DB_PATH = tmp_path / "test_stock.db"
    await db.init_db()
    
    # 初始化後應有預設種子資料
    groups = await db.get_all_groups()
    assert len(groups) >= 3
    treasure_group = next(g for g in groups if g.name == "尋找寶物")
    assert len(treasure_group.items) == 10
    
    # 建立新群組
    new_group = await db.create_group("我的測試群組")
    assert new_group.name == "我的測試群組"
    
    # 新增股票
    item = await db.add_item_to_group(new_group.id, "2330", "台積電", "TSE", "STOCK")
    assert item.code == "2330"
    
    # 重新排序
    await db.add_item_to_group(new_group.id, "2454", "聯發科", "TSE", "STOCK")
    await db.reorder_items(new_group.id, ["2454", "2330"])
    
    groups_after = await db.get_all_groups()
    target = next(g for g in groups_after if g.id == new_group.id)
    assert [i.code for i in target.items] == ["2454", "2330"]
    
    # 刪除項目
    await db.remove_item_from_group(new_group.id, "2454")
    groups_after2 = await db.get_all_groups()
    target2 = next(g for g in groups_after2 if g.id == new_group.id)
    assert len(target2.items) == 1
    
    # 刪除群組
    await db.delete_group(new_group.id)
    groups_final = await db.get_all_groups()
    assert all(g.id != new_group.id for g in groups_final)

    # 測試多群組多次連續重新排序
    g_a = await db.create_group("群組A")
    g_b = await db.create_group("群組B")
    g_c = await db.create_group("群組C")
    
    # 第一次排序: B, C, A
    await db.reorder_groups([g_b.id, g_c.id, g_a.id])
    groups_reordered1 = await db.get_all_groups()
    custom_ids_1 = [g.id for g in groups_reordered1 if g.id in (g_a.id, g_b.id, g_c.id)]
    assert custom_ids_1 == [g_b.id, g_c.id, g_a.id]

    # 第二次連續排序: C, A, B
    await db.reorder_groups([g_c.id, g_a.id, g_b.id])
    groups_reordered2 = await db.get_all_groups()
    custom_ids_2 = [g.id for g in groups_reordered2 if g.id in (g_a.id, g_b.id, g_c.id)]
    assert custom_ids_2 == [g_c.id, g_a.id, g_b.id]


@pytest.mark.asyncio
async def test_paused_subscriptions_toggle(tmp_path):
    settings.DB_PATH = tmp_path / "test_paused.db"
    await db.init_db()

    g1 = await db.create_group("測試群組1")
    g2 = await db.create_group("測試群組2")
    await db.add_item_to_group(g1.id, "2330", "台積電", "TSE", "STOCK")
    await db.add_item_to_group(g2.id, "2330", "台積電", "TSE", "STOCK")
    await db.add_item_to_group(g1.id, "2454", "聯發科", "TSE", "STOCK")

    assert "2330" in await db.get_all_subscribed_codes()
    assert "2454" in await db.get_all_subscribed_codes()
    assert await db.get_paused_codes() == []

    # 全域停止訂閱 2330
    paused = await db.toggle_code_paused("2330")
    assert paused is True
    assert await db.get_paused_codes() == ["2330"]
    subscribed = await db.get_all_subscribed_codes()
    assert "2330" not in subscribed
    assert "2454" in subscribed

    # 再次切換恢復訂閱 2330
    paused_again = await db.toggle_code_paused("2330")
    assert paused_again is False
    assert await db.get_paused_codes() == []
    assert "2330" in await db.get_all_subscribed_codes()
