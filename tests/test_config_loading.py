

def test_load_config_parses_new_sections(tmp_path):
    """voice/embedding/retention/backup 这些新段落必须被 load_config 真正读进去。"""
    from findy.config import load_config

    path = tmp_path / "c.yaml"
    path.write_text(
        "voice:\n  enabled: true\n  input_device: \"plughw:2,0\"\n  vosk_model_dir: models/x\n"
        "embedding:\n  enabled: true\n  link_threshold: 0.9\n  score_weight: 0.3\n"
        "retention:\n  keep_days: 21\n"
        "backup:\n  keep: 3\n",
        encoding="utf-8",
    )
    cfg = load_config(path)
    assert cfg.voice.enabled is True
    assert cfg.voice.input_device == "plughw:2,0"
    assert cfg.voice.vosk_model_dir == "models/x"
    assert cfg.embedding.enabled is True
    assert cfg.embedding.link_threshold == 0.9
    assert cfg.embedding.score_weight == 0.3
    assert cfg.retention.keep_days == 21
    assert cfg.backup.keep == 3
