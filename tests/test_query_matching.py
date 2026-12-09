

def _v8_db_with_objects(tmp_path, names):
    """构造一个只有 objects 的最小库，用于查询匹配排序测试。"""
    from findy.config import Config
    from findy.db import Database
    from findy.refactor.store import V8Store

    cfg = Config()
    cfg.app.data_dir = str(tmp_path / "data")
    cfg.app.db_path = str(tmp_path / "data" / "q.sqlite")
    cfg.app.images_dir = str(tmp_path / "data" / "images")
    cfg.app.crops_dir = str(tmp_path / "data" / "crops")
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.init_schema()
    store = V8Store(db)
    for name in names:
        store.create_object(display_name=name, category=name, user_confirmed=False)
    return cfg, db


def test_query_prefers_exact_name_over_substring(tmp_path):
    """"鼠标在哪"不能答成"黑色鼠标垫"（子串误命中）。"""
    from findy.classes import ObjectCatalog
    from findy.query import _answer_last_seen_v8
    from findy.query import parse_query

    cfg, db = _v8_db_with_objects(tmp_path, ["鼠标", "黑色鼠标垫"])
    catalog = ObjectCatalog([], {}, [])
    plan = parse_query("鼠标在哪", catalog)
    result = _answer_last_seen_v8(db, cfg, catalog, plan, "鼠标在哪")
    assert result is not None
    top = result["results"][0]
    assert top["label"] == "鼠标", f"应优先精确匹配「鼠标」，实际 {top['label']}"


def test_query_dedupes_same_label(tmp_path):
    """同名物品只给一条结果（避免"6 个可能"的噪音）。"""
    from findy.classes import ObjectCatalog
    from findy.query import _answer_last_seen_v8, parse_query

    cfg, db = _v8_db_with_objects(tmp_path, ["耳机", "耳机", "耳机"])
    catalog = ObjectCatalog([], {}, [])
    plan = parse_query("耳机在哪", catalog)
    result = _answer_last_seen_v8(db, cfg, catalog, plan, "耳机在哪")
    assert result is not None
    labels = [r["label"] for r in result["results"]]
    assert labels.count("耳机") == 1, f"同名应去重，实际 {labels}"


def test_not_found_reports_existing_objects(tmp_path):
    """问不存在的物品时，不能谎称"还没有任何物品记录"。"""
    from findy.classes import ObjectCatalog
    from findy.query import _answer_last_seen_v8, parse_query

    cfg, db = _v8_db_with_objects(tmp_path, ["耳机", "纸盒", "鼠标"])
    catalog = ObjectCatalog([], {}, [])
    plan = parse_query("钥匙在哪", catalog)
    result = _answer_last_seen_v8(db, cfg, catalog, plan, "钥匙在哪")
    assert result is None, "v8 查不到时应回落给调用方处理"
    # 直接验证 not_found 的提示语
    from findy.query import _not_found

    out = _not_found(db, cfg, catalog, plan, reason="没有找到「钥匙」的记录")
    assert "没有任何物品记录" not in out["answer"], f"不应说假话：{out['answer']}"
    assert "3 件物品" in out["answer"] or "已记录" in out["answer"]
