"""python3 -m unittest discover tests"""
import json
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import build_consolidation_graph as graph  # noqa: E402
import lawlib as L  # noqa: E402
import lookup  # noqa: E402
import pending  # noqa: E402
import sync_laws  # noqa: E402
import verify_citations as verify  # noqa: E402


def law_text(title, promulgated, number, effective, articles, clause) -> str:
    """legalize-kr 형식의 법령 본문. articles: [(조문, 제목, 본문)]"""
    y, m, d = (int(x) for x in promulgated.split("-"))
    body = "".join(f"##### {jo}{f' ({name})' if name else ''}\n\n{text}\n\n" for jo, name, text in articles)
    return (f"---\n제목: {title}\n법령MST: {number}\n법령ID: '1'\n법령구분: 법률\n소관부처:\n- 국토교통부\n"
            f"공포일자: {promulgated}\n공포번호: '{number}'\n시행일자: {effective}\n상태: 시행\n"
            f"첨부파일:\n- 별표번호: '0001'\n  별표가지번호: '00'\n  제목: '기준(제2조 관련)'\n---\n\n"
            f"# {title}\n\n{body}## 부칙\n\n부칙 <제{number}호,{y}.{m}.{d}>\n\n제1조(시행일) {clause}\n")


OLD = [("제1조", "목적", "이 법은 목적을 정한다."),
       ("제2조", "허가", "**①** 허가를 받아야 한다.\n\n  1\\. 건축\n  2\\. 형질변경\n\n**②** 신고할 수 있다."),
       ("제3조", "신고", "신고하여야 한다."),
       ("제5조", "벌칙", "벌칙을 정한다.")]
NEW = [("제1조", "목적", "이 법은 목적을 정한다."),
       ("제2조", "허가", "**①** 허가를 받아야 한다. <개정 2026.6.1>\n\n  1\\. 건축\n  2\\. 토석채취\n\n**②** 신고할 수 있다."),
       ("제3조", "", "삭제 <2026.6.1>"),
       ("제4조", "협의", "협의하여야 한다.")]


def versions(effective, clause, new=NEW):
    texts = [law_text("시험법", "2025-01-01", 1, "2025-01-01", OLD, "이 법은 공포한 날부터 시행한다."),
             law_text("시험법", "2026-06-01", 2, effective, new, clause)]
    return [(L.parse_frontmatter(t), t) for t in texts]


class Parsing(unittest.TestCase):
    def test_frontmatter_and_articles(self):
        meta, text = versions("2026-12-02", "")[1]
        self.assertEqual(meta["소관부처"], ["국토교통부"])
        self.assertEqual(meta["첨부파일"][0]["제목"], "기준(제2조 관련)")
        arts = {a.jo: a for a in L.parse_articles(text)}
        self.assertEqual(list(arts), ["제1조", "제2조", "제3조", "제4조"])       # 부칙의 제1조는 빼야 한다
        self.assertTrue(arts["제3조"].deleted)
        self.assertEqual([(p.no, [i.no for i in p.items]) for p in arts["제2조"].paras], [(1, ["1", "2"]), (2, [])])
        line = text.splitlines()[arts["제2조"].line - 1]
        self.assertEqual(line, "##### 제2조 (허가)")

    def test_repealed_rules_are_left_out(self):
        for name in ("자연공원법", "폐기물관리법", "환경영향평가법"):       # 시행규칙.md는 옛 규칙을 폐지한 규칙이다
            self.assertEqual([L.kind_order(p) for p in L.law_files(name)], [0, 1, 2], name)


class Pending(unittest.TestCase):
    def test_dates(self):
        day = date(2026, 6, 1)
        for text, want in (("공포한 날", "2026-06-01"), ("공포 후 6개월이 경과한 날", "2026-12-02"),
                           ("공포 후 1년 6개월이 경과한 날", "2027-12-02"), ("2027년 3월 9일", "2027-03-09")):
            self.assertEqual(pending.resolve_when(pending.WHEN_RE.search(text), day).isoformat(), want)

    def test_scope(self):
        got = pending.parse_scope("제52조제5항 및 제6항, 제7조부터 제9조까지, 별표 4의 개정규정", ["제7조", "제8조", "제9조"])
        self.assertCountEqual(got, [("제52조", 5, None), ("제52조", 6, None), ("제7조", None, None), ("제8조", None, None),
                                    ("제9조", None, None), ("별표 4",)])

    def state(self, found, jo, on):
        with mock.patch.object(pending, "load", lambda: {"시험법/법률.md": found}):
            return pending.state("시험법/법률.md", jo, on)

    def test_whole_act_not_in_force(self):
        found = pending.compute(versions("2026-12-02", "이 법은 공포 후 6개월이 경과한 날부터 시행한다."), "2026-09-01")
        self.assertEqual(set(found["조문"]), {"제2조", "제3조", "제4조", "제5조"})
        changed = self.state(found, "제2조", "2026-09-01")
        self.assertEqual(changed["시행예정"][0]["범위"], ["제1항제2호"])          # 개정표시만 바뀐 항은 세지 않는다
        self.assertIn("형질변경", changed["현행본문"])
        self.assertEqual(self.state(found, "제3조", "2026-09-01")["현행제목"], "신고")     # 삭제 예정
        self.assertEqual(self.state(found, "제4조", "2026-09-01")["현행본문"], "")         # 신설 예정
        self.assertEqual(self.state(found, "제5조", "2026-09-01")["현행제목"], "벌칙")     # laws/에서 이미 빠짐
        self.assertIsNone(self.state(found, "제2조", "2026-12-02"))                       # 시행일부터는 laws/가 현행

    def test_upcoming_by_item(self):
        new = [*NEW[:1], ("제2조", "허가 등", NEW[1][2].replace("토석채취\n", "토석채취\n  3\\. 벌채\n")), *NEW[2:]]
        found = pending.compute(versions("2026-12-02", "이 법은 공포 후 6개월이 경과한 날부터 시행한다.", new), "2026-09-01")
        self.assertEqual(found["조문"]["제2조"][0]["시행"], {"2026-12-02": ["제목", "제1항제2호", "제1항제3호"]})
        changed, added = {"시행예정": ["2026-12-02"]}, {"시행예정": ["2026-12-02"], "신설": True}
        with mock.patch.object(pending, "load", lambda: {"시험법/법률.md": found}):
            for unit, want in ((("제2조",), changed), (("제2조", "제1항"), changed), (("제2조", "제1항", "1"), {}),
                               (("제2조", "제1항", "2"), changed), (("제2조", "제1항", "3"), added), (("제2조", "제2항"), {}),
                               (("제4조",), added), (("제1조",), {})):
                self.assertEqual(pending.upcoming("시험법/법률.md", *unit, on="2026-09-01"), want, unit)

    def test_proviso_delays_one_article(self):
        clause = "이 법은 공포한 날부터 시행한다. 다만, 제2조제1항제2호의 개정규정은 공포 후 1년이 경과한 날부터 시행한다."
        found = pending.compute(versions("2026-06-01", clause), "2026-09-01")
        self.assertEqual(list(found["조문"]), ["제2조"])
        self.assertEqual(self.state(found, "제2조", "2026-09-01")["시행예정"][0]["시행일자"], "2027-06-02")

    def test_overlapping_amendments_have_no_single_current_text(self):
        new = [(j, n, t.replace("**②** 신고할 수 있다.", "**②** 신고하여야 한다.")) for j, n, t in NEW]
        clause = "이 법은 공포한 날부터 시행한다. 다만, 제2조제1항제2호의 개정규정은 공포 후 1년이 경과한 날부터 시행한다."
        found = pending.compute(versions("2026-06-01", clause, new), "2026-09-01")
        self.assertIsNone(self.state(found, "제2조", "2026-09-01")["현행본문"])


class Consolidation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.corpus = graph.Corpus()

    def refs(self, text):
        out = {}
        for r in graph.find_refs(text, "시험법", self.corpus):
            if r.jo:
                out.setdefault(r.law, []).append(r.jo)
        return out

    def test_list_sentences(self):
        for text, want in (
                ("승인을 받은 경우에는 다음 각 호의 허가ㆍ인가 또는 신고를 받은 것으로 본다.", "인허가"),
                ("통합심의를 거친 경우에는 다음 각 호의 심의를 거친 것으로 본다.", "통합심의"),
                ("준공인가를 받은 때에는 다음 각 호의 준공검사ㆍ준공인가를 받은 것으로 본다.", "준공"),
                ("다음 각 호의 어느 하나에 해당하는 경우에는 제1항에 따른 승인을 받은 것으로 본다.", None)):
            self.assertEqual(graph.deemed_list(text), want, text)

    def test_inline_sentences(self):
        for text, want in (
                ("지구를 지정ㆍ고시한 때에는 「공익사업을 위한 토지 등의 취득 및 보상에 관한 법률」 제20조에 따른 "
                 "사업인정 및 그 고시가 있은 것으로 본다.", {"사업인정"}),
                ("허가를 받은 경우에는 「국토의 계획 및 이용에 관한 법률」 제56조에 따라 허가를 받은 것으로 본다.", {"인허가"})):
            self.assertEqual(set(graph.deemed_inline(text, "시험법", self.corpus)), want, text)

    def test_references(self):
        self.assertEqual(self.refs("「산지관리법」 제14조ㆍ제15조에 따른 허가, 같은 법 제15조의2에 따른 신고 및 제7조에 따른 승인"),
                         {"산지관리법": ["제14조", "제15조", "제15조의2"], "시험법": ["제7조"]})
        self.assertEqual(self.refs("「농지법」 제34조부터 제36조까지")["농지법"], ["제34조", "제35조", "제36조"])

    def test_well_known_provisions(self):
        kinds = {(e["법령"], e["조문"] + e["항"]): e["유형"] for e in L.load_json(graph.OUT_DIR / "graph.json")}
        for law, where, kind in (
                ("국토의 계획 및 이용에 관한 법률", "제61조제1항", "인허가"), ("건축법", "제11조제5항", "인허가"),
                ("주택법", "제19조제1항", "인허가"), ("주택법", "제27조제2항", "사업인정"),
                ("도시개발법", "제9조제2항", "지역지정"), ("도시 및 주거환경정비법", "제85조제1항", "준공"),
                ("산업입지 및 개발에 관한 법률", "제22조제2항", "사업인정")):
            self.assertEqual(kinds.get((law, where)), kind, f"{law} {where}")


class Lookup(unittest.TestCase):
    def one(self, text):
        found = lookup.query(text)
        self.assertEqual(found["종류"], "조문", text)
        return found["결과"][0]

    def test_article_queries(self):
        for text in ("산지관리법 14조", "산지관리법 제14조", "산지관리법제14조", "산지관리법 제14조제1항", "산지관리법 14조 1호"):
            self.assertEqual(self.one(text)["제목"], "산지전용허가", text)
        self.assertEqual(self.one("국토계획법 시행령 55조")["법령"], "국토의 계획 및 이용에 관한 법률 시행령")
        found = self.one("산지관리법 14조")
        self.assertIn(("건축법", "제11조제5항"), {(g["모법령"], g["모조문"]) for g in found["의제받는경로"]})
        json.dumps(found, ensure_ascii=False)

    def test_law_and_annex_queries(self):
        for text in ("산지관리법", "산지관리법 시행령", "산지관리법시행규칙"):
            self.assertEqual(lookup.query(text)["종류"], "법령", text)
        for text in ("농지법 시행령 별표 1", "농지법 별표1"):
            found = lookup.query(text)
            self.assertEqual((found["종류"], found["결과"][0]["법령"]), ("별표", "농지법 시행령"), text)
            self.assertIn("농업인 주택", found["결과"][0]["내용"])
        self.assertGreater(len(lookup.query("농지법 별표")["결과"]), 1)
        self.assertTrue(all("감면" in a["제목"] for a in lookup.query("감면 별표")["결과"]["별표"]))

    def test_outdated_annex_copy(self):
        def saved(link):
            return lookup.finish_annexes([{"별표": "별표 1", "본문": "curated/annexes/농지법/시행령-별표1.md",
                                           "_키": "농지법/시행령.md", "_링크": link}], None)[0]
        link = L.parse_frontmatter((ROOT / "curated/annexes/농지법/시행령-별표1.md").read_text(encoding="utf-8"))["파일링크"]
        self.assertNotIn("저장본", saved(link))
        self.assertIn("저장본", saved(link + "0"))

    def test_past_date_is_refused(self):
        self.assertEqual(lookup.query("산지관리법 14조", on="2020-01-01")["종류"], "없음")

    def test_search_ignores_middle_dot_and_spaces(self):
        for text in ("점용사용허가", "점용ㆍ사용허가", "점용·사용 허가"):
            names = [p["이름"] for p in lookup.query(text)["결과"]["인허가"]]
            self.assertIn("공유수면 점용ㆍ사용허가", names, text)

    def test_not_found(self):
        for text in ("무슨법 3조", "산지관리법 999조", "ㅁㄴㅇㄹㅁㄴㅇㄹ"):
            self.assertEqual(lookup.query(text)["종류"], "없음", text)

    def test_shows_text_in_force(self):
        def step(title, text):
            return [{"공포일자": "2026-06-01", "공포번호": "1", "시행": {"2099-01-01": []}, "직전본문": text, "직전제목": title}]
        fake = {"산지관리법/법률.md": {"조문": {"제14조": step("옛 산지전용허가", "옛 본문"), "제999조": step("곧 없어질 조문", "남은 본문")}},
                "건축법/법률.md": {"조문": {"제11조": step("건축허가", "옛 본문")}}}
        with mock.patch.object(pending, "load", lambda: fake):
            now = self.one("산지관리법 14조")
            self.assertEqual((now["제목"], now["시행전개정"]["현행본문"]), ("옛 산지전용허가", "옛 본문"))
            self.assertEqual(self.one("산지관리법 999조")["제목"], "곧 없어질 조문")
            last = now["의제받는경로"][-1]                    # 옛 본문에는 의제 조항이 없으니 아직 시행 전인 의제다
            self.assertEqual((last["모법령"], last["모조문"], last["신설"]), ("건축법", "제11조제5항", True))
            self.assertTrue(any(x["조문"] == "제999조" for x in lookup.query("곧 없어질")["결과"]["조문"]))


class Verify(unittest.TestCase):
    def report(self, text):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(L, "ROOT", Path(tmp)):
            path = Path(tmp) / "문서.md"
            path.write_text(text, encoding="utf-8")
            rep = verify.Report()
            verify.check_document(path, rep)
        return rep

    def check(self, text):
        rep = self.report(text)
        return [m for level, _, m in rep.rows if level == "깨짐"], rep.count

    def test_deeming_item_not_in_force(self):
        step = {"공포일자": "2026-06-01", "공포번호": "1", "시행": {"2099-03-09": ["제1항제7호"]},
                "직전본문": "**①** 다음 각 호의 허가를 받은 것으로 본다.\n\n  1\\. 건축허가"}
        text = "- **의제** — 주택법 제19조제1항. 농지법 제34조, 건축법 제11조"
        with mock.patch.object(pending, "load", lambda: {"주택법/법률.md": {"조문": {"제19조": [step]}}}):
            for doc, want in ((text, 1), (text + ". 2099년 3월 9일부터", 0)):
                self.assertEqual(sum(level == "확인" for level, _, _ in self.report(doc).rows), want, doc)

    def test_good_document(self):
        broken, count = self.check(
            "# 주택\n\n**근거법: 주택법** (공공주택은 공공주택 특별법 병행)\n\n"
            "- 승인 — 제15조 (사업계획의 승인), 시행령 제27조 (사업계획의 승인)\n"
            "- 소음 — 소음ㆍ진동관리법 제22조 (특정공사의 사전신고 등)\n  - 배출시설 — 제8조 (배출시설의 설치 신고 및 허가 등)\n"
            "- **인허가 의제** — 제19조제1항 (다른 법률에 따른 인가ㆍ허가 등의 의제 등). 산지관리법 제14조,\n  농지법 제34조\n\n"
            "`산지관리법 제999조`\n")
        self.assertEqual(broken, [])
        self.assertEqual((count["문서 인용"], count["의제 목록"]), (7, 1))

    def test_broken_documents(self):
        for text, want in (
                ("- 산지관리법 제999조", "없음"),
                ("- 산지관리법 제14조 (농지전용허가)", "제목은"),
                ("- 없는법 제3조", "수록되지 않은"),
                ("- 제3조", "알 수 없는"),
                ("- **의제** — 주택법 제19조. 주차장법 제19조", "의제 항목이 아님"),
                ("- **의제** — 주택법 제54조", "의제 조항이 아님")):
            broken, _ = self.check(text)
            self.assertTrue(len(broken) == 1 and want in broken[0], (text, broken))


class Sync(unittest.TestCase):
    def test_sync_from_clone(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            src, laws, data = tmp / "src", tmp / "laws", tmp / "data"
            (src / "kr" / "시험법").mkdir(parents=True)
            (src / "kr" / "다른법").mkdir()
            data.mkdir()
            (data / "law-list.tsv").write_text("01_시험\t시험법\n01_시험\t사라진법\n", encoding="utf-8")
            (laws / "목록에서뺀법").mkdir(parents=True)

            def git(*args):
                subprocess.run(["git", "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                               check=True, capture_output=True)
            git("init", "-q")
            for _, text in versions("2099-01-01", "이 법은 2099년 1월 1일부터 시행한다."):
                (src / "kr" / "시험법" / "법률.md").write_text(text, encoding="utf-8")
                (src / "kr" / "다른법" / "법률.md").write_text(text, encoding="utf-8")
                git("add", "-A")
                git("commit", "-q", "-m", "x")
            with mock.patch.multiple(L, LAWS_DIR=laws, DATA_DIR=data), \
                    mock.patch.object(pending, "PENDING_FILE", data / "pending.json"), \
                    mock.patch.object(sync_laws, "META_FILE", data / "sync-meta.json"), \
                    mock.patch.object(sys, "argv", ["sync_laws.py", str(src)]), \
                    mock.patch("sys.stdout"), mock.patch("sys.stderr"):
                self.assertEqual(sync_laws.main(), 1)                                    # 사라진법이 원본에 없음
            self.assertEqual((laws / "시험법" / "법률.md").read_text(encoding="utf-8"), text)
            self.assertEqual(sorted(p.name for p in laws.iterdir()), ["시험법"])
            meta = json.loads((data / "sync-meta.json").read_text(encoding="utf-8"))
            self.assertEqual((meta["원본에없는법령"], meta["변경"]["추가"]), (["사라진법"], ["시험법/법률.md"]))
            self.assertTrue(re.fullmatch(r"[0-9a-f]{40}", meta["원본커밋"]))
            found = json.loads((data / "pending.json").read_text(encoding="utf-8"))["파일"]
            self.assertEqual(set(found["시험법/법률.md"]["조문"]), {"제2조", "제3조", "제4조", "제5조"})

    def test_script_refuses_other_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = subprocess.run([str(ROOT / "scripts" / "sync.sh"), tmp], capture_output=True)
        self.assertEqual(run.returncode, 2)


if __name__ == "__main__":
    unittest.main()
