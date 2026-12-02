"""Exercise an existing v1 library, forward links, stable targets and duplicate names."""

import base64
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "packages/dsh-alcor-secretary"))
from business.knowledge import Knowledge
from business.knowledge_index import connect
from business.knowledge_graph import install_references


def check(path, version):
    with connect(path) as db:
        db.executescript(
            (
                Path(__file__).resolve().parents[2] / "packages/dsh-alcor-secretary/business/knowledge_schema.sql"
            ).read_text()
        )
        db.execute("""INSERT INTO sources(id,title,kind,note,url,filename,page_count,index_notice,collection,archived)
                      VALUES('old','提纲','note','参考 [[课程大纲]]','','',1,'','课程',1)""")
        if version == 2:
            install_references(db)
        db.execute(f"PRAGMA user_version={version}")
    db.close()
    library = Knowledge(path)

    def call(method, **args):
        return library.invoke(method, args, None)

    try:
        assert call("collections") == ["课程"]
        migrated = call("read", id="old")
        assert migrated["revision"] == 1 and migrated["archived"] == 0 and migrated["text"] == "参考 [[课程大纲]]"
        assert call("create_folder", parent="课程", name="数据结构") == {"path": "课程/数据结构"}
        assert call("search", collection="课程/数据结构")["items"] == []
        assert call("graph")["nodes"][0]["id"] == "old"
        syllabus = call("save", title="课程大纲", text="第三章")
        sid = syllabus["id"]
        assert call("links", id=sid)["incoming"][0]["id"] == "old"
        moved = call("move", id="old", revision=1, **{"from": "课程", "collection": "课程/数据结构"})
        assert (moved["id"], moved["revision"], moved["collection"]) == ("old", 2, "课程/数据结构")
        assert call("search", collection="课程/数据结构")["items"][0]["id"] == "old"
        assert call("links", id=sid)["incoming"][0]["id"] == "old"
        assert call("read", id="old", revision=1)["text"] == migrated["text"]
        assert call("graph", collection="课程")["nodes"] == []
        (child,) = call("graph_view", collection="课程")["nodes"]
        assert child["id"] == "old" and child["collection"] == "课程/数据结构"
        local = call("graph_view", collection="课程", focus_id="old", query="无匹配")
        assert local["edges"] == [{"source": "old", "target": sid}]
        assert [n["id"] for n in local["nodes"] if n["matched"]] == ["old"]
        for previous, destination in [("课程", ""), ("课程/数据结构", "不存在")]:
            try:
                call("move", id="old", revision=2, **{"from": previous, "collection": destination})
            except ValueError:
                pass
            else:
                raise AssertionError("stale source or missing destination accepted")
        call("move", id="old", revision=2, **{"from": "课程/数据结构", "collection": "课程"})
        other = call("save", title="课程大纲", text="同名")
        note = call("save", title="笔记", text="[[课程大纲]] 和 `[[提纲]]`")
        assert not call("links", id=note["id"])["outgoing"]
        syllabus = call("edit", id=sid, revision=1, title="新名称", text="第三章")
        assert call("links", id="old")["outgoing"][0]["id"] == sid
        assert call("links", id=note["id"])["outgoing"][0]["id"] == other["id"]
        content = ("[[id:" + sid + "|大纲]] [[提纲|参考]] [[提纲]]\n```md\n[[课程大纲]]\n```").encode()
        md = call(
            "store_file",
            title="讲义",
            filename="讲义.md",
            text="",
            kind="text",
            content=base64.b64encode(content).decode(),
            pages=[content.decode()],
        )
        referencing = call(
            "save",
            title="索引",
            text="[讲义](%E8%AE%B2%E4%B9%89.md) [站外](https://example.org/a.md)",
        )
        assert call("links", id=referencing["id"])["outgoing"][0]["id"] == md["id"]
        assert {x["id"] for x in call("links", id=md["id"])["outgoing"]} == {"old", sid}
        assert {r["id"] for r in call("graph", query="新名称")["nodes"]} == {"old", sid, md["id"]}
        matches = call("graph_view", query="新名称", limit=1)
        assert [n["id"] for n in matches["nodes"] if n["matched"]] == [sid]
        pages = ["```md\n分段", "[[课程大纲]]\n```\n[[新", "名称]] 与 [[提纲]]"]
        split = call(
            "store_file",
            title="跨页",
            filename="多页.md",
            text="",
            kind="text",
            content=base64.b64encode("".join(pages).encode()).decode(),
            pages=pages,
        )
        assert {r["id"] for r in call("links", id=split["id"])["outgoing"]} == {sid, "old"}
        assert call("read", id=split["id"], page=2, include_links=True)["body_links"] == []
        page = call("read", id=split["id"], page=3, include_links=True)
        (span,) = page["body_links"]
        assert page["text"][span["start"] : span["end"]] == "[[提纲]]"
        scoped = call("graph", collection="课程")
        assert [x["id"] for x in scoped["nodes"]] == ["old"] and not scoped["edges"]
        assert call("archive", id=sid, revision=2)["archived"]
        assert not call("links", id="old")["outgoing"]
        call("restore", id=sid, revision=3)
        assert call("links", id="old")["outgoing"][0]["id"] == sid
        moved = call("edit", id="old", revision=3, title="提纲", text="独立资料", collection="课程/数据结构")
        assert "old" not in [x["id"] for x in call("links", id=sid)["incoming"]]
        assert moved["id"] == "old" and not call("search", collection="课程")["items"]
        assert call("search", collection="课程/数据结构")["items"][0]["id"] == "old"
        assert call("search", query="独立资料")["items"][0]["collection"] == "课程/数据结构"
        call("delete", id=md["id"], revision=1)
        assert not call("links", id=referencing["id"])["outgoing"]
        call("save", title="讲义.md", text="另一份同名资料")
        assert not call("links", id=referencing["id"])["outgoing"]
        (unresolved,) = call("read", id=referencing["id"], include_links=True)["body_links"]
        assert unresolved["label"] == "讲义" and unresolved["id"] is None
        call("save", title="提纲补充", text="补充材料", collection="课程/数据结构")
        call("save", title="外部提纲", text="其他资料", collection="课程表")
        titles = call("graph_titles", collection="课程", query="提纲")
        assert [row["title"] for row in titles] == ["提纲", "提纲补充"]
        assert titles[0] == {"id": "old", "title": "提纲", "collection": "课程/数据结构"}
        assert call("graph_titles", query="找不到") == []
        renamed = call("rename", id=syllabus["id"], revision=4, name="最终大纲")
        assert renamed["title"] == "最终大纲" and renamed["note"] == "第三章"
        try:
            call("rename", id=sid, revision=4, name="过期的修改")
        except ValueError as error:
            assert "资料已变化" in str(error)
        else:
            raise AssertionError("stale rename accepted")
        assert call("read", id=sid, revision=4)["title"] == "新名称"
        assert sid in {x["id"] for x in call("links", id=split["id"])["outgoing"]}
        assert call("graph_titles", query="最终大纲")[0]["id"] == sid
        file = call("rename", id=split["id"], revision=split["revision"], name="跨页说明")
        assert call("original", id=file["id"])["filename"] == "多页.md"
        assert call("read", id=file["id"], page=2)["text"] == pages[1]
        call("create_folder", parent="课程", name="空目录")
        for invalid in ("课程表", " ", "x/y", "..", "长" * 100):
            try:
                call("rename_folder", path="课程", name=invalid)
            except ValueError:
                pass
            else:
                raise AssertionError("invalid or conflicting folder rename accepted")
        before = call("read", id="old")
        assert call("rename_folder", path="课程", name="新课程") == {"path": "新课程"}
        assert set(call("collections")) == {"新课程", "新课程/数据结构", "新课程/空目录", "课程表"}
        after = call("read", id="old")
        assert after["collection"] == "新课程/数据结构" and after["revision"] == before["revision"] + 1
        assert call("read", id="old", revision=before["revision"])["collection"] == "课程/数据结构"
        assert call("search", collection="课程表")["items"][0]["title"] == "外部提纲"
        # A collection introduced by an older save may only have its leaf stored.
        call("save", title="日志", text="备注", collection="旧%_/子")
        call("rename_folder", path="旧%_", name="新目录")
        assert "新目录/子" in call("collections")
        assert not library.db.execute("PRAGMA foreign_key_check").fetchall()
    finally:
        library.close()


with tempfile.TemporaryDirectory() as temp:
    for version in (1, 2):
        check(Path(temp) / f"library-v{version}.sqlite3", version)
