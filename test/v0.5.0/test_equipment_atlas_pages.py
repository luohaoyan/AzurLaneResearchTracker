"""装备图鉴分页、下载范围及异常退出回归测试。"""
from __future__ import annotations

import csv
import json
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests
from PIL import Image

from core.data import crawler_sync, crawler_update, equipment_crawler as atlas
from core.data.equipment_identity import confirm_empty_history


SHELL = "<h1>装备图鉴</h1>CardSelectTr.js 查询到结果 <b>0</b> 个，每页显示 0 个"
MORE = '<span class="smw-template-furtherresults"><a href="/next">更多结果</a></span>'
ITEM = """
<div class="divsort jntj-1" data-param1="设备, 货物" data-param3="紫色">
  <a href="/blhx/兵装补给(航空)#T0"><img src="/supply.jpg"></a>
</div>
"""
PLANE = """
<li data-type="轰炸机" data-rarity="彩色" data-category="装备">
  <a href="/blhx/文件:错误.jpg" title="文件:错误.jpg">
    <img src="data:image/gif;base64,AAAA" data-srcset="/small.jpg 1x, /plane.jpg 2x">
  </a>
  <a href="/blhx/试作舰载型Ta_152C-1/R14#T0" title="试作舰载型Ta 152C-1/R14">图鉴</a>
</li>
"""
SPECIAL = """
<div class="divsort" data-param1="特殊兵装" data-param3="金色">
  <a href="/blhx/专属#T0"><img src="/excluded.jpg"></a>
</div>
<div data-category="特殊兵装" data-type="专属" data-rarity="金色">
  <a href="/blhx/专属二#T0"><img src="/excluded2.jpg"></a>
</div>
"""


def _response(body: str | bytes, status: int = 200) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response._content = body.encode() if isinstance(body, str) else body
    return response


def _page(html: str) -> requests.Response:
    return _response(json.dumps({"parse": {"text": {"*": html}}}))


def _jpeg() -> bytes:
    stream = BytesIO()
    Image.new("RGB", (115, 115)).save(stream, "JPEG")
    return stream.getvalue()


@pytest.fixture
def crawler(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> atlas.EquipmentCrawler:
    config = {
        "request": {"delay_seconds": 0},
        "image": {"download_workers": 1, "delay_seconds": 0},
    }
    manager = Mock()
    manager.data_dir = tmp_path / "project/data"
    (manager.data_dir / "user_records").mkdir(parents=True)
    confirm_empty_history(manager.data_dir, new_install=False)
    manager.get_all.return_value = [
        {"name": "试作舰载型Ta 152C-1/R14#T0", "equipment_id": "S9-001"},
        {"name": "已占用", "equipment_id": "G0002"},
    ]
    monkeypatch.setattr(atlas, "get_equipment_manager", lambda: manager)
    return atlas.EquipmentCrawler(config_data=config, workspace_root=tmp_path, session=Mock())


@pytest.mark.parametrize("mode", ["sample", "all"])
@pytest.mark.parametrize("external", [False, True], ids=["internal-stage", "external-stage"])
def test_only_equipment_reaches_download_and_csv(crawler, mode, external, tmp_path, monkeypatch):
    """只请求普通装备图片，保持阶段表字段、编码和 ID 兼容。"""
    project = tmp_path / "project"
    crawler.workspace_root = (tmp_path if external else project) / "stage"
    monkeypatch.setattr(atlas.PathManager, "get_project_root", lambda: project)
    monkeypatch.setattr(atlas.PathManager, "get_work_dir", lambda: tmp_path)
    crawler.session.get.side_effect = [
        _response(SHELL), _page(ITEM + SPECIAL + MORE), _page(ITEM + PLANE),
        _response(_jpeg()), _response(_jpeg()),
    ]
    result = crawler.crawl_all() if mode == "all" else crawler.crawl_sample()
    calls = crawler.session.get.call_args_list
    assert len(calls) == 5
    for call, offset in zip(calls[1:3], [0, 3]):
        assert call.args[0] == "https://wiki.biligame.com/blhx/api.php"
        query = call.kwargs["params"]["text"]
        assert "[[分类:装备]]" in query and "兵装" not in query
        assert f"offset={offset}" in query
    assert [call.args[0] for call in calls[3:]] == [
        "https://wiki.biligame.com/supply.jpg", "https://wiki.biligame.com/plane.jpg"
    ]
    assert result.library_csv_path.read_bytes().startswith(b"\xef\xbb\xbf")
    with result.library_csv_path.open(encoding="utf-8-sig", newline="") as stream:
        assert list(csv.reader(stream)) == [
            ["equipment_id", "name", "rarity_id", "type"],
            ["G0003", "兵装补给(航空)#T0", "3", "设备, 货物"],
            ["S9-001", "试作舰载型Ta 152C-1/R14#T0", "5", "轰炸机"],
        ]
    with result.images_csv_path.open(encoding="utf-8-sig", newline="") as stream:
        header, *rows = csv.reader(stream)
    assert header == ["equipment_id", "image_path"]
    assert [row[0] for row in rows] == ["G0003", "S9-001"]
    assert rows[0][1].endswith("/images/elite/G0003.jpg")
    assert rows[1][1].endswith("/images/ultra_rare/S9-001.jpg")
    for (_, text), downloaded in zip(rows, result.image_paths, strict=True):
        path = Path(text)
        assert path.is_absolute() == external
        assert (project / path).samefile(downloaded)

    # 外部 stage 可记录绝对路径，但正式表必须能随项目搬迁。
    research = tmp_path / "research"
    crawler_sync._write_csv(
        research / "research_equipment_stage.csv",
        [{"equipment_id": "S9-001", "name": "试作舰载型Ta 152C-1/R14#T0", "phase_number": "9"}],
        ["equipment_id", "name", "phase_number"],
    )
    crawler_sync._write_csv(
        research / "research_phases_stage.csv",
        [{"phase_number": "9", "name": "第九期", "equipment_list": "S9-001"}],
        crawler_sync.CSV_PHASE_FIELDNAMES,
    )
    task = crawler_sync.CrawlerDataSynchronizer(project_root=project, config_data={"source": {}})
    saved = task.sync(equipment_run_dir=result.workspace_dir, research_run_dir=research)
    with saved.equipment_images_path.open(encoding="utf-8-sig", newline="") as stream:
        formal = {row["equipment_id"]: Path(row["image_path"]) for row in csv.DictReader(stream)}
    assert formal == {
        "G0003": Path("data/images/elite/G0003.jpg"),
        "S9-001": Path("data/images/ultra_rare/S9-001.jpg"),
    }
    for eid, text in rows:
        assert not formal[eid].is_absolute()
        assert (project / formal[eid]).read_bytes() == (project / text).read_bytes()


def test_invalid_duplicate_does_not_hide_valid_tiers(crawler):
    broken = ITEM.replace("/supply.jpg", "data:image/gif;base64,AAAA")
    cards = crawler.fetch_cards(broken + ITEM + ITEM + ITEM.replace("#T0", "#T1"))
    assert [card.name for card in cards] == ["兵装补给(航空)#T0", "兵装补给(航空)#T1"]
    assert cards[0].image_url.endswith("/supply.jpg")
    assert cards[0].page_order == 2


def test_total_continues_paging_without_more_link(crawler):
    crawler.session.get.side_effect = [
        _response(SHELL), _page('<span id="atlas-count">2</span>' + ITEM), _page(PLANE)
    ]
    assert len(crawler.fetch_cards()) == 2
    assert "offset=1" in crawler.session.get.call_args.kwargs["params"]["text"]


def test_category_titles_keep_ids_and_exclude_unrelated_types(crawler):
    direct = PLANE.replace("R14#T0", "R14T0")
    unrelated = "".join(ITEM.replace("设备, 货物", kind) for kind in ["兵装", "装备外观", "设计图"])
    cards = crawler.fetch_cards(unrelated + direct + PLANE)
    assert [card.name for card in cards] == ["试作舰载型Ta 152C-1/R14#T0"]
    assert cards[0].source_url.endswith("R14T0")


@pytest.mark.parametrize("responses, error", [
    ([_response("请稍后重试", 429)], "请求失败"),
    ([_response("<html>访问验证</html>")], "未解析到有效装备"),
    ([_response(SPECIAL)], "未解析到有效装备"),
    ([_response(SHELL), _response("<html>维护中</html>")], "响应格式异常"),
    ([_response(SHELL), _response('{"error":{"code":"badvalue"}}')], "查询失败"),
    ([_response(SHELL), _page(ITEM + MORE), _page(ITEM)], "内容重复"),
    ([_response(SHELL), _page(ITEM + MORE), _page("<div/>")], "未解析到有效装备"),
    ([_response(SHELL), _page('<span id="atlas-count">2</span>' + ITEM + ITEM)], "数量不符"),
    ([_response(ITEM), _response("<html>图片错误</html>")], "图片无法解码"),
])
def test_failure_stops_before_sync(crawler, responses, error, tmp_path, monkeypatch):
    crawler.session.get.side_effect = responses
    monkeypatch.setattr(crawler_update, "get_equipment_crawler", lambda: crawler)
    monkeypatch.setattr(crawler_update, "get_research_crawler", lambda: pytest.fail("不应进入科研阶段"))
    monkeypatch.setattr(crawler_update, "get_crawler_data_synchronizer", lambda: pytest.fail("不应同步"))
    with pytest.raises(atlas.EquipmentAtlasError, match=error):
        crawler_update.run_update()
    assert not list(tmp_path.rglob("*.csv"))
    assert not list(tmp_path.rglob("*.jpg"))
