"""조회ㆍ별표ㆍ인용 검증ㆍ동기화ㆍ의제 그래프 도구 시험. 사용: python -X utf8 -I tests/test_tools.py"""
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "tests")]

import annexes  # noqa: E402
import build_consolidation_graph as graph  # noqa: E402
import build_current as build  # noqa: E402
import lawlib as L  # noqa: E402
import lookup  # noqa: E402
import screen  # noqa: E402
import verify_citations as verify  # noqa: E402

SANJI = L.LAWS_DIR / "산지관리법" / "법률.md"


def law_text(title, promulgated, number, effective, articles, clause="이 법은 공포한 날부터 시행한다.", annex="기준(제2조 관련)"):
    """legalize-kr 형식의 법령 본문. articles: [(조문, 제목, 본문)]"""
    y, m, d = (int(x) for x in promulgated.split("-"))
    body = "".join(f"##### {jo}{f' ({name})' if name else ''}\n\n{text}\n\n" for jo, name, text in articles)
    return (f"---\n제목: {title}\n법령MST: {number}\n법령ID: '1'\n법령구분: 법률\n소관부처:\n- 국토교통부\n"
            f"공포일자: {promulgated}\n공포번호: '{number}'\n시행일자: {effective}\n상태: 시행\n"
            f"첨부파일:\n- 별표번호: '0001'\n  별표가지번호: '00'\n  제목: '{annex}'\n---\n\n"
            f"# {title}\n\n{body}## 부칙\n\n부칙 <제{number}호,{y}.{m}.{d}>\n\n제1조(시행일) {clause}\n")


OLD = [("제1조", "목적", "이 법은 목적을 정한다."),
       ("제2조", "허가", "**①** 허가를 받아야 한다.\n\n  1\\. 건축\n  2\\. 형질변경\n    가\\. 절토\n\n**②** 신고할 수 있다."),
       ("제3조", "", "삭제 <2024.1.1>")]
NEW = [OLD[0], ("제2조", "허가", OLD[1][2].replace("형질변경", "토석채취")), OLD[2], ("제4조", "협의", "협의하여야 한다.")]


@contextlib.contextmanager
def planned(files):
    """시행 예정본을 꾸며 넣는다. files: {"법령/파일.md": {조문: (제목, 본문, 시행일)}}"""
    caches = (lookup.amendment, lookup.articles_of)
    with tempfile.TemporaryDirectory() as tmp:
        for key, arts in files.items():
            path = Path(tmp) / key
            path.parent.mkdir(parents=True)
            path.write_text("".join(f"##### {jo}{f' ({t})' if t else ''}\n\n{body}\n\n" for jo, (t, body, _) in arts.items()),
                            encoding="utf-8")
        days = {key: {jo: [day] for jo, (_, _, day) in arts.items()} for key, arts in files.items()}
        name = lambda p: p.relative_to(L.ROOT if p.is_relative_to(L.ROOT) else tmp).as_posix()  # noqa: E731
        for c in caches:
            c.cache_clear()
        try:
            with mock.patch.multiple(lookup, PENDING_DIR=Path(tmp), pending=lambda: days, rel=name):
                yield
        finally:
            for c in caches:
                c.cache_clear()


class Parsing(unittest.TestCase):
    def test_frontmatter_and_articles(self):
        text = law_text("시험법", "2025-01-01", 1, "2025-01-01", OLD) + "\n##### 제9조 (경과조치)\n\n부칙의 조문\n"
        meta = L.parse_frontmatter(text)
        self.assertEqual((meta["소관부처"], meta["첨부파일"][0]["제목"]), (["국토교통부"], "기준(제2조 관련)"))
        arts = {a.jo: a for a in L.parse_articles(text)}
        self.assertEqual(list(arts), ["제1조", "제2조", "제3조"])                 # 부칙의 조문은 세지 않는다
        self.assertTrue(arts["제3조"].deleted)
        first, second = arts["제2조"].paras
        self.assertEqual([(i.no, i.text) for i in first.items], [("1", "건축"), ("2", "형질변경\n가. 절토")])
        self.assertEqual((second.no, second.items), (2, []))
        self.assertEqual(text.splitlines()[arts["제2조"].line - 1], "##### 제2조 (허가)")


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
        self.assertIn(("건축법", "제11조⑤"), {(g["모법령"], g["모조문"]) for g in found["의제받는경로"]})
        self.assertIn("산지전용허가", found["인허가명"])
        json.dumps(found, ensure_ascii=False)                                   # MCP로 그대로 내보낼 수 있어야 한다

    def test_law_and_annex_queries(self):
        for text in ("산지관리법", "산지관리법 시행령", "산지관리법시행규칙"):
            self.assertEqual(lookup.query(text)["종류"], "법령", text)
        for text in ("농지법 시행령 별표 1", "농지법 별표1"):
            found = lookup.query(text)
            self.assertEqual((found["종류"], found["결과"][0]["법령"]), ("별표", "농지법 시행령"), text)
            self.assertIn("농업인 주택", found["결과"][0]["내용"])
        self.assertGreater(len(lookup.query("농지법 별표")["결과"]), 1)
        self.assertTrue(all("감면" in a["제목"] for a in lookup.query("감면 별표")["결과"]["별표"]))

    def test_names(self):
        """띄어쓰기ㆍ가운뎃점이 다르거나 옛 이름이어도 같은 법령으로 본다"""
        self.assertEqual(lookup.current("소음ㆍ진동규제법"), "소음ㆍ진동관리법")
        for text in ("점용사용허가", "점용ㆍ사용허가", "점용·사용 허가"):
            names = [L.norm(p["이름"]) for p in lookup.query(text)["결과"]["인허가"]]
            self.assertIn("공유수면점용사용허가", names, text)

    def test_not_found(self):
        for text in ("무슨법 3조", "산지관리법 999조", "ㅁㄴㅇㄹㅁㄴㅇㄹ", "관리법 3조"):
            self.assertEqual(lookup.query(text)["종류"], "없음", text)
        for text, code in (("산지관리법 14조", 0), ("무슨법 3조", 1)):
            run = subprocess.run([sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts" / "lookup.py"), "--json", text],
                                 capture_output=True)
            self.assertEqual((run.returncode, json.loads(run.stdout.decode("utf-8"))["질의"]), (code, text))

    def test_repealed_rules_do_not_hide_current_ones(self):
        """옛 시행규칙을 폐지한 규칙은 싣지 않고, 부처 이름이 붙은 현행 시행규칙을 찾는다"""
        for name in ("자연공원법", "폐기물관리법", "환경영향평가법"):
            self.assertEqual([L.kind_order(p) for p in L.law_files(name)], [0, 1, 2], name)
            self.assertEqual(self.one(f"{name} 시행규칙 1조")["제목"], "목적", name)

    def test_planned_amendments(self):
        now = L.read_law(SANJI)[1]
        plan = {"제14조": ("산지전용허가", now["제14조"].text + "\n  99\\. 새로 넣은 호", "2099-01-01"),
                "제15조": ("", "삭제 <2098.1.1>", "2099-01-01"),
                "제15조의2": (now["제15조의2"].title, now["제15조의2"].text + " <개정 2098.1.1>", "2099-01-01"),
                "제16조": (now["제16조"].title, "**①** 바뀐 글", "2020-01-01"),
                "제999조": ("새 조문", "새로 정한다.", "2099-01-01")}
        with planned({"산지관리법/법률.md": plan}):
            changed = self.one("산지관리법 14조")
            self.assertNotIn("새로 넣은 호", changed["본문"])                    # 본문은 시행 중인 글이다
            self.assertEqual((changed["개정예정"]["구분"], changed["개정예정"]["시행일"]), ("개정", ["2099-01-01"]))
            self.assertEqual([(c["위치"].split("항")[-1], c["개정후"]) for c in changed["개정예정"]["바뀌는곳"]],
                             [("제99호", "새로 넣은 호")])
            self.assertEqual(self.one("산지관리법 15조")["개정예정"]["구분"], "삭제")
            self.assertNotIn("개정예정", self.one("산지관리법 15조의2"))          # 개정 표시만 다르면 개정이 아니다
            self.assertTrue(self.one("산지관리법 16조")["개정예정"]["동기화필요"])   # 시행일이 지났는데 반영되지 않았다
            self.assertEqual(self.one("산지관리법 999조")["개정예정"]["구분"], "신설")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                lookup.Printer(False).result(lookup.query("산지관리법 999조"))
            self.assertIn("아직 시행 전", out.getvalue())

    def test_planned_change_of_a_deeming_item(self):
        host = L.LAWS_DIR / "건축법" / "법률.md"
        text = L.read_law(host)[1]["제11조"].text
        item = next(i for e in lookup.graph() if (e["법령"], e["조문"], e.get("항")) == ("건축법", "제11조", "⑤")
                    for i in e["항목"] if "산지관리법" in i["원문"])

        def flagged(old, new):
            self.assertEqual(text.count(old), 1)
            with planned({"건축법/법률.md": {"제11조": ("건축허가", text.replace(old, new), "2099-01-01")}}):
                return ["개정예정" in g for g in lookup.deemed_by("산지관리법", "제14조") if g["모조문"] == "제11조⑤"]
        self.assertEqual(flagged(item["원문"], "없어진 의제"), [True])
        self.assertEqual(flagged("「사도법」", "「다른법」"), [False])            # 다른 호만 바뀐다

    def test_deeming_written_as_one_sentence(self):
        host = next(g for g in lookup.deemed_by("소음ㆍ진동관리법", "제22조") if g["모법령"] == "대기환경보전법")
        self.assertEqual((host["모조문"], host["호"]), ("제24조③", []))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            lookup.Printer(False).result(lookup.query("대기환경보전법 24조"))
        self.assertIn("이 조항의 효과 [인허가의제] 제24조③: 소음ㆍ진동관리법 제22조", out.getvalue())


class Annexes(unittest.TestCase):
    LINK = "https://www.law.go.kr/LSW/flDownload.do?flSeq=1"

    def page(self, no, total, text):
        body = (f"법령 별표서식 파일(HWP 변환 — 표 포함) — 쪽 {no}/{total}\n{self.LINK}\n\n{text}\n\n"
                "출처: 국가법령정보센터(법제처) — 원문 확인\n기준일: 2026-12-24\n안내문")
        return json.dumps({"message": {"content": [{"type": "tool_result", "content": [{"type": "text", "text": body}]}]}},
                          ensure_ascii=False)

    def run_import(self, tmp, *pages):
        row = {"용도": "시험", "디렉토리": "시험법", "구분": "시행령", "별표": "별표 1", "메모": "",
               "경로": Path(tmp) / "시험법" / "시행령-별표1.md", "법령": {"제목": "시험법 시행령", "공포일자": "", "시행일자": ""},
               "원문": {"제목": "기준(제2조 관련)", "파일링크": self.LINK, "PDF링크": "pdf"}}
        log = Path(tmp) / "log.jsonl"
        log.write_text("\n".join(self.page(*p) for p in pages) + "\n깨진 줄 별표서식 파일(\n", encoding="utf-8")
        with mock.patch.multiple(annexes, wanted=lambda: [row], attach_source=lambda r: r), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            annexes.do_import([log])
        return row["경로"], out.getvalue()

    def test_import_from_session_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, _ = self.run_import(tmp, (1, 2, "앞쪽"))
            self.assertFalse(path.exists())                                     # 쪽이 빠졌으면 저장하지 않는다
            path, out = self.run_import(tmp, (2, 2, "뒤쪽 | 표"), (1, 2, "앞쪽"))
            self.assertIn("신규 1건", out)
            self.assertTrue(annexes.body_of(path).endswith("앞쪽\n뒤쪽 | 표"))
            self.assertEqual(L.parse_frontmatter(path.read_text(encoding="utf-8"))["파일링크"], self.LINK)

    def test_copy_taken_before_an_amendment(self):
        path = L.LAWS_DIR / "농지법" / "시행령.md"

        def copies():
            return [a.get("저장본") for a in lookup.annexes_of(path) if a["별표"] == "별표 1"]
        self.assertEqual(copies(), [None])
        where, link = annexes.saved(path, "별표 1")
        with mock.patch.object(annexes, "saved", lambda *a: (where, link + "0")):
            self.assertEqual(copies(), ["법령이 개정되기 전 파일"])


class Verify(unittest.TestCase):
    def test_repository_has_no_broken_citation(self):
        self.assertEqual(verify.run()[0], [])

    def test_items_of_a_deeming_provision(self):
        path, jo = L.LAWS_DIR / "주택법" / "법률.md", "제19조"
        now = L.read_law(path)[1][jo]
        last = now.text.split("\n\n**②**")[0]
        with planned({"주택법/법률.md": {jo: (now.title, last + "\n  99\\. 새 의제", "2099-03-09")}}):
            for text, broken in (("제19조제1항제1호", 0), ("제19조제1항제77호", 1),
                                 ("제19조제1항제99호", 1), ("제19조제1항제99호(2099년 3월 9일 시행)", 0),
                                 ("국토계획법 제56조제1항제2호·제77호", 0)):       # 뒤의 호도 제56조의 것이다
                self.assertEqual(len(verify.check_items("문서", path, jo, text)), broken, text)


class DeemingGraph(unittest.TestCase):
    def refs(self, text):
        return {r["법령"]: r["조문"] for r in graph.parse_refs(text, "시험법")}

    def test_references(self):
        for text, want in (
                ("「산지관리법」 제14조ㆍ제15조에 따른 허가, 같은 법 제15조의2에 따른 신고", {"산지관리법": ["제14조", "제15조", "제15조의2"]}),
                ("제20조에 따른 신고", {"시험법": ["제20조"]}),
                ("「도로법」 제61조에 따른 허가. 다만, 제15조에 따른 작성자와 같은 경우로 한정한다", {"도로법": ["제61조"]}),
                ("「도로법」 제61조에 따른 허가(제5조에 따른 구역은 제외한다)", {"도로법": ["제61조"]}),
                ("「도로법」 제61조에 따른 허가(같은 법 제107조에 따른 협의를 포함한다)", {"도로법": ["제61조", "제107조"]})):
            self.assertEqual(self.refs(text), want, text)

    def test_taking_sentences(self):
        law = "「공익사업을 위한 토지 등의 취득 및 보상에 관한 법률」 제20조제1항 및 제22조에 따른 "
        for text in ("사업인정 및 사업인정의 고시가 있은 것으로 본다.", "사업인정으로 보며,", "사업인정 및 사업인정고시로 본다."):
            self.assertTrue(graph.TAKING_RE.search(law + text), text)
        self.assertFalse(graph.TAKING_RE.search(law + "사업인정고시일은 실시계획의 고시일로 본다."))

    def test_handwritten_citations_are_checked_against_the_text(self):
        self.assertEqual(graph.stale_forms(), [])
        key = ("laws/택지개발촉진법/법률.md", "제3조", "⑧")
        for table, row, value in (
                ("SENTENCE_FORMS", key, ("", graph._refs("국토의 계획 및 이용에 관한 법률 제52조"))),        # 조문이 다름
                ("SENTENCE_FORMS", (*key[:2], "⑦"), ("", graph._refs("국토의 계획 및 이용에 관한 법률 제51조"))),   # 항이 밀림
                ("ITEM_REFS", ("laws/관광진흥법/법률.md", "제16조", "④", "본문"), graph._refs("주택법 제15조")),   # 법령이 다름
                ("ITEM_REFS", ("laws/관광진흥법/법률.md", "제58조", "①", "19"), graph._refs("관광진흥법 제15조"))):   # 호가 밀림
            with mock.patch.dict(getattr(graph, table), {row: value}):
                self.assertEqual(len(graph.stale_forms()), 1, row)

    def test_well_known_provisions(self):
        found = {(e["법령"], e["조문"] + e.get("항", "")): e for e in lookup.graph()}
        for law, where, kind in (
                ("국토의 계획 및 이용에 관한 법률", "제61조", "인허가의제"), ("건축법", "제11조⑤", "인허가의제"),
                ("주택법", "제19조", "인허가의제"), ("도시개발법", "제9조②", "인허가의제"), ("도로법", "제27조⑦", "인허가의제"),
                ("산업입지 및 개발에 관한 법률", "제22조②", "사업인정의제"), ("국토의 계획 및 이용에 관한 법률", "제42조", "역방향")):
            self.assertEqual(found[law, where]["유형"], kind, f"{law} {where}")
        self.assertEqual(sum(e["유형"] == "사업인정의제" and e["법령"] == "주택법" for e in found.values()), 1)


class ScreenMarks(unittest.TestCase):
    """한 문장으로 된 의제가 화면(screen.py)에 틀리게 나오지 않는지"""

    def test_driver_permits_do_not_borrow_other_triggers(self):
        items = screen.consolidation_index()[screen.norm_law("항만법"), "제98조"]
        cited = {(c["법령"], jo) for i in items for c in i["인용"] for jo in c["조문"]}
        self.assertIn(("산업입지 및 개발에 관한 법률", "제17조"), cited)
        self.assertNotIn(("산업입지 및 개발에 관한 법률", "제6조"), cited)      # 산업단지 지정(②항)은 기본계획 고시의 효과다

    def test_marks_name_the_permit(self):
        hosts = {f"{s['법령']} {s['조문']}{s['항']}": s["제목"] for s in screen.load_deemed()["산지관리법", "제14조"]}
        self.assertEqual((hosts["사방사업법 제14조③"], hosts["건축법 제11조⑤"]), ("사방지 행위허가", "건축허가"))
        self.assertEqual(screen.deemed_names({"의제": ["가법 제1조①(행위제한 허가)", "나법 제2조(행위제한 허가)", "건축법 제11조⑤(건축허가)"]}),
                         ["행위제한 허가", "건축허가"])


class BuildCurrent(unittest.TestCase):
    def test_build_from_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, out = Path(tmp) / "src", Path(tmp) / "out"
            (out / "data").mkdir(parents=True)
            (out / "data" / "law-list.tsv").write_text("01_시험\t시험법\n01_시험\t별표법\n01_시험\t사라진법\n", encoding="utf-8")
            (out / "laws" / "목록에서뺀법").mkdir(parents=True)
            (out / "laws" / "목록에서뺀법" / "법률.md").write_text("옛 파일", encoding="utf-8")

            def git(*args):
                return subprocess.run(["git", "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@example.com",
                                       "-c", "commit.gpgsign=false", *args], check=True, capture_output=True).stdout.decode().strip()

            def commit(files):
                for name, text in files.items():
                    (src / "kr" / name).parent.mkdir(parents=True, exist_ok=True)
                    (src / "kr" / name).write_text(text, encoding="utf-8", newline="\n")
                git("add", "-A")
                git("commit", "-q", "-m", "x")
                return git("rev-parse", "HEAD")

            src.mkdir()
            git("init", "-q", "-b", "main")
            later = "이 법은 2099년 1월 1일부터 시행한다."
            commit({"시험법/법률.md": law_text("시험법", "2025-01-01", 1, "2025-01-01", OLD),
                    "별표법/법률.md": law_text("별표법", "2025-01-01", 1, "2025-01-01", OLD),
                    "시험법/시행규칙.md": "---\n제목: 시험법 시행규칙\n시행일자: 2020-01-01\n---\n\n# 시험법 시행규칙\n\n시험법 시행규칙을 폐지한다.\n",
                    "다른법/법률.md": law_text("다른법", "2025-01-01", 1, "2025-01-01", OLD)})
            tip = commit({"시험법/법률.md": law_text("시험법", "2026-06-01", 2, "2099-01-01", NEW, later),
                          "별표법/법률.md": law_text("별표법", "2026-06-01", 2, "2099-01-01", OLD, later, "새 기준(제2조 관련)")})
            git("checkout", "-q", "--orphan", "other")                          # 작업 폴더의 브랜치가 아니라 --ref를 읽는다
            commit({"시험법/법률.md": "엉뚱한 글"})

            argv = ["build_current.py", "--src", str(src), "--ref", "main", "--date", "2026-09-01"]
            with mock.patch.multiple(build, ROOT=out, LAWS=out / "laws", PENDING=out / "laws-pending"), \
                    contextlib.redirect_stdout(io.StringIO()):
                with mock.patch.object(sys, "argv", [*argv, "--check"]):
                    build.main()
                self.assertFalse((out / "data" / "sync-meta.json").exists())
                with mock.patch.object(sys, "argv", argv):
                    self.assertEqual(build.main(), 1)                           # 사라진법이 원본에 없다

            files = sorted(p.relative_to(out).as_posix() for p in out.glob("laws*/*/*.md"))
            self.assertEqual(files, ["laws-pending/시험법/법률.md", "laws/별표법/법률.md", "laws/시험법/법률.md"])
            text = (out / "laws" / "시험법" / "법률.md").read_text(encoding="utf-8")
            self.assertIn("형질변경", text)
            self.assertNotIn("제4조", text)
            days = json.loads((out / "laws-pending" / "articles.json").read_text(encoding="utf-8"))
            self.assertEqual(days, {"시험법/법률.md": {"제2조": ["2099-01-01"], "제4조": ["2099-01-01"]}})
            # 별표만 바꾸는 미시행 개정: 머리말도 시행 중인 판본의 것이어야 한다
            head = L.parse_frontmatter((out / "laws" / "별표법" / "법률.md").read_text(encoding="utf-8"))
            self.assertEqual((head["시행일자"], head["첨부파일"][0]["제목"]), ("2025-01-01", "기준(제2조 관련)"))
            info = json.loads((out / "data" / "sync-meta.json").read_text(encoding="utf-8"))
            self.assertEqual((info["원본커밋"], info["기준일"], info["법령"], info["파일"], info["예정본"]), (tip, "2026-09-01", 2, 2, 1))

    def test_effective_dates(self):
        day = date(2026, 6, 1)
        for text, want in (("공포한 날", "2026-06-01"), ("공포 후 6개월이 경과한 날", "2026-12-02"),
                           ("공포 후 1년 6개월이 경과한 날", "2027-12-02"), ("2027년 3월 9일", "2027-03-09")):
            self.assertEqual(build.when(build.WHEN.search(text), day).isoformat(), want)


if __name__ == "__main__":
    unittest.main()
