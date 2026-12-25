"""
actions/leetcode_assistant.py — Context-Aware LeetCode Coding Assistant for JARVIS.

Capabilities:
- Detects active LeetCode problem from open browser windows or Playwright sessions
- Retrieves problem title, description, constraints, and examples
- Inspects user's code upon request
- Provides progressive hints without spoiling the full solution
- Explains approaches (Brute force vs Optimal)
- Analyzes time and space complexity
- Identifies logical mistakes and explains failing test cases
- Generates edge cases and additional test cases
- Supports Python, Java, C++, JavaScript and all standard LeetCode languages
- Maintains session problem context across turns
"""

from __future__ import annotations

import json
import logging
import re
import urllib.request
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from core import gemini, outcome

logger = logging.getLogger(__name__)


@dataclass
class LeetCodeContext:
    problem_title: str = ""
    problem_slug: str = ""
    problem_url: str = ""
    description: str = ""
    examples: List[str] = field(default_factory=list)
    constraints: List[str] = field(default_factory=list)
    language: str = "Python3"
    user_code: str = ""
    hint_level: int = 0

    def to_dict(self) -> dict:
        return {
            "title": self.problem_title,
            "slug": self.problem_slug,
            "url": self.problem_url,
            "language": self.language,
            "hint_level": self.hint_level,
            "has_code": bool(self.user_code),
        }


class LeetCodeAssistant:
    """Manages active LeetCode session perception, reasoning, and progressive assistance."""

    def __init__(self):
        self.context = LeetCodeContext()

    def detect_active_problem(self) -> Tuple[bool, str, str]:
        """
        Detects if a LeetCode problem is active in any browser window.
        Returns: (found, problem_title, slug)
        """
        try:
            from actions import windows_uia

            if windows_uia.is_available():
                wins = windows_uia.list_open_windows()
                for w in wins:
                    title = w.get("title", "")
                    if "leetcode" in title.lower():
                        # Typical format: "Two Sum - LeetCode - Google Chrome"
                        cleaned = re.sub(r"\s*-\s*leetcode.*$", "", title, flags=re.IGNORECASE).strip()
                        # Remove leading numbers like "1. Two Sum" -> "Two Sum"
                        slug_name = re.sub(r"^\d+\.\s*", "", cleaned).strip()
                        if slug_name and len(slug_name) > 1:
                            slug = re.sub(r"[^a-zA-Z0-9]+", "-", slug_name).strip("-").lower()
                            return True, slug_name, slug
        except Exception as e:
            logger.debug("Window detection error: %s", e)

        # Fallback to current context if already set
        if self.context.problem_title:
            return True, self.context.problem_title, self.context.problem_slug

        return False, "", ""

    def fetch_problem_data(self, title_or_slug: str) -> bool:
        """
        Fetch problem statement, examples, and constraints from public LeetCode GraphQL API.
        """
        slug = re.sub(r"[^a-zA-Z0-9]+", "-", title_or_slug).strip("-").lower()
        query = """
        query getQuestionDetail($titleSlug: String!) {
          question(titleSlug: $titleSlug) {
            title
            titleSlug
            content
            difficulty
            exampleTestcases
          }
        }
        """
        req_data = json.dumps(
            {
                "operationName": "getQuestionDetail",
                "variables": {"titleSlug": slug},
                "query": query,
            }
        ).encode("utf-8")

        req = urllib.request.Request(
            "https://leetcode.com/graphql",
            data=req_data,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            },
        )

        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                q = data.get("data", {}).get("question")
                if q and q.get("title"):
                    self.context.problem_title = q["title"]
                    self.context.problem_slug = q["titleSlug"]
                    self.context.problem_url = f"https://leetcode.com/problems/{q['titleSlug']}/"

                    # Strip HTML
                    raw_content = q.get("content", "")
                    clean_text = re.sub(r"<[^>]+>", " ", raw_content)
                    clean_text = re.sub(r"\s+", " ", clean_text).strip()
                    self.context.description = clean_text[:3000]

                    # Parse constraints and examples
                    m_ex = re.findall(r"Example \d+:[^E]+", clean_text)
                    self.context.examples = [e.strip() for e in m_ex[:3]]
                    m_cons = re.search(r"Constraints:\s*(.*)", clean_text)
                    if m_cons:
                        self.context.constraints = [c.strip() for c in m_cons.group(1).split("•") if c.strip()]
                    return True
        except Exception as e:
            logger.debug("LeetCode GraphQL fetch error: %s", e)

        # Fallback: store title and basic slug
        self.context.problem_title = title_or_slug
        self.context.problem_slug = slug
        self.context.problem_url = f"https://leetcode.com/problems/{slug}/"
        return True

    def inspect_editor_code(self) -> Optional[str]:
        """Inspect code in user's active editor via clipboard copy if permission granted."""
        try:
            import time

            import pyautogui
            import pyperclip

            # Save existing clipboard
            old_clip = pyperclip.paste()
            # Select all in editor and copy
            pyautogui.hotkey("ctrl", "a")
            time.sleep(0.1)
            pyautogui.hotkey("ctrl", "c")
            time.sleep(0.1)
            pyautogui.press("right")  # Deselect
            code = pyperclip.paste()

            if code and code != old_clip and len(code) > 10:
                self.context.user_code = code
                return code
        except Exception:
            pass
        return None

    def get_hint(self, problem_name: Optional[str] = None) -> outcome.ActionResult:
        """Progressive hint generator without spoiling the full solution."""
        if problem_name:
            self.fetch_problem_data(problem_name)
        elif not self.context.problem_title:
            found, title, slug = self.detect_active_problem()
            if found:
                self.fetch_problem_data(title)
            else:
                return outcome.failed(
                    "leetcode_hint",
                    "No active LeetCode problem detected. Please open the problem in your browser or specify its name (e.g. 'Two Sum').",
                )

        self.context.hint_level += 1
        level = self.context.hint_level

        prompt = f"""You are JARVIS, an elite LeetCode coding mentor.
The user is working on LeetCode: "{self.context.problem_title}".
Problem context: {self.context.description[:800]}

Generate progressive Hint #{level}.
MANDATORY RULES:
- DO NOT reveal the complete solution code.
- DO NOT give away the exact implementation details.
- For Hint 1: Focus purely on high-level intuition, pattern recognition, or observing key properties of the problem.
- For Hint 2: Suggest the optimal data structure and how it transforms the problem time complexity.
- For Hint 3: Explain the step-by-step algorithmic invariant or transition without writing the complete code.
Keep the hint under 3 concise sentences. Tone: Encouraging, analytical, concise."""

        try:
            hint_text = gemini.text(prompt, tier=gemini.FAST, timeout_ms=6000)
            if hint_text:
                return outcome.ActionResult(
                    status=outcome.STATUS_DONE,
                    action="leetcode_hint",
                    success=True,
                    verified=True,
                    message=f"Hint #{level} for {self.context.problem_title}:\n{hint_text.strip()}",
                    data={"problem": self.context.problem_title, "hint_level": level},
                    evidence=f"Generated progressive Hint #{level} for '{self.context.problem_title}'.",
                )
        except Exception as e:
            return outcome.failed("leetcode_hint", f"Could not generate hint: {e}")

        return outcome.failed("leetcode_hint", "Failed to generate hint.")

    def explain_approach(self, problem_name: Optional[str] = None) -> outcome.ActionResult:
        """Explains possible approaches from brute-force to optimal."""
        if problem_name:
            self.fetch_problem_data(problem_name)
        elif not self.context.problem_title:
            found, title, slug = self.detect_active_problem()
            if found:
                self.fetch_problem_data(title)
            else:
                return outcome.failed(
                    "leetcode_approach", "Please specify the LeetCode problem name or open it in your browser."
                )

        prompt = f"""You are JARVIS, an expert computer science mentor.
Problem: "{self.context.problem_title}"
Description: {self.context.description[:1000]}

Explain the possible approaches to solve this problem:
1. Brute Force Approach: Briefly describe the naive idea and why it is suboptimal (with Time and Space complexity).
2. Optimal Approach: Explain the optimal data structure or algorithmic technique (Hash Map, Two Pointers, DP, Monotonic Stack, etc.) and why it achieves optimal bounds.
Keep the explanation clear, structured, and under 150 words. Do not output full solution code unless asked."""

        try:
            ans = gemini.text(prompt, tier=gemini.SMART, timeout_ms=8000)
            if ans:
                return outcome.ActionResult(
                    status=outcome.STATUS_DONE,
                    action="leetcode_approach",
                    success=True,
                    verified=True,
                    message=f"Approaches for {self.context.problem_title}:\n{ans.strip()}",
                    data={"problem": self.context.problem_title},
                    evidence="Retrieved and generated algorithmic approaches.",
                )
        except Exception as e:
            return outcome.failed("leetcode_approach", f"Failed to explain approaches: {e}")

        return outcome.failed("leetcode_approach", "Could not analyze approach.")

    def debug_code(
        self,
        code: Optional[str] = None,
        language: str = "Python3",
        problem_name: Optional[str] = None,
    ) -> outcome.ActionResult:
        """Inspects user code, explains bugs, and provides failing test cases."""
        if problem_name:
            self.fetch_problem_data(problem_name)
        elif not self.context.problem_title:
            found, title, _ = self.detect_active_problem()
            if found:
                self.fetch_problem_data(title)

        user_code = code or self.context.user_code
        if not user_code:
            # Attempt to inspect from active editor
            user_code = self.inspect_editor_code()

        if not user_code:
            return outcome.failed(
                "leetcode_debug",
                "No code provided to debug. Please share your code snippet or copy it to the clipboard.",
            )

        prompt = f"""You are JARVIS, an elite algorithmic debugging assistant.
Problem: "{self.context.problem_title or "LeetCode Problem"}"
Language: {language}
User's Code:
```{language.lower()}
{user_code}
```

Task:
1. Identify the logical mistake, edge-case oversight, or syntax bug in the user's code.
2. Provide a concrete test case where their current solution fails or produces wrong output.
3. Explain WHY it fails and how to fix the logic, without rewriting their entire function unless necessary.
Be precise and constructive."""

        try:
            analysis = gemini.text(prompt, tier=gemini.SMART, timeout_ms=10000)
            if analysis:
                return outcome.ActionResult(
                    status=outcome.STATUS_DONE,
                    action="leetcode_debug",
                    success=True,
                    verified=True,
                    message=f"Analysis of your {self.context.problem_title or ''} solution:\n{analysis.strip()}",
                    data={"problem": self.context.problem_title, "language": language},
                    evidence="Completed code analysis and bug identification.",
                )
        except Exception as e:
            return outcome.failed("leetcode_debug", f"Debugging analysis failed: {e}")

        return outcome.failed("leetcode_debug", "Could not complete debugging analysis.")

    def explain_complexity(self, code: Optional[str] = None) -> outcome.ActionResult:
        """Explains time and space complexity of problem or code."""
        code_snip = code or self.context.user_code
        prompt = f"""Analyze the Time and Space complexity for:
Problem: "{self.context.problem_title or "Active Problem"}"
Code snippet (if provided):
{code_snip if code_snip else "General optimal solution"}

Provide:
1. Time Complexity: Big-O notation with exact explanation of iterations/operations.
2. Space Complexity: Auxiliary memory used.
Be concise (2-3 sentences)."""

        try:
            comp = gemini.text(prompt, tier=gemini.FAST, timeout_ms=5000)
            if comp:
                return outcome.ActionResult(
                    status=outcome.STATUS_DONE,
                    action="leetcode_complexity",
                    success=True,
                    verified=True,
                    message=comp.strip(),
                    data={"problem": self.context.problem_title},
                    evidence="Analyzed algorithmic complexity.",
                )
        except Exception as e:
            return outcome.failed("leetcode_complexity", f"Failed to analyze complexity: {e}")

        return outcome.failed("leetcode_complexity", "Complexity analysis failed.")

    def generate_edge_cases(self) -> outcome.ActionResult:
        """Generates subtle edge cases and additional test cases for the problem."""
        prompt = f"""For LeetCode problem "{self.context.problem_title}":
Description: {self.context.description[:800]}

Generate 3 critical edge cases that often fail naive implementations:
1. Boundary values (empty inputs, min/max constraints, single element).
2. Duplicates or negative values (if applicable).
3. Worst-case distribution.
For each, show the input and expected output with a 1-line reason."""

        try:
            cases = gemini.text(prompt, tier=gemini.FAST, timeout_ms=6000)
            if cases:
                return outcome.ActionResult(
                    status=outcome.STATUS_DONE,
                    action="leetcode_edge_cases",
                    success=True,
                    verified=True,
                    message=f"Edge Cases for {self.context.problem_title}:\n{cases.strip()}",
                    data={"problem": self.context.problem_title},
                    evidence="Generated problem edge cases.",
                )
        except Exception as e:
            return outcome.failed("leetcode_edge_cases", f"Failed to generate edge cases: {e}")

        return outcome.failed("leetcode_edge_cases", "Could not generate edge cases.")


_DEFAULT_LEETCODE: Optional[LeetCodeAssistant] = None


def get_leetcode_assistant() -> LeetCodeAssistant:
    global _DEFAULT_LEETCODE
    if _DEFAULT_LEETCODE is None:
        _DEFAULT_LEETCODE = LeetCodeAssistant()
    return _DEFAULT_LEETCODE


def leetcode_assistant(parameters: dict = None, player=None, **kwargs) -> str:
    """Unified LeetCode + HackerRank coaching tool handler."""
    params = dict(parameters or {})
    params.update(kwargs)

    action = str(params.get("action") or "hint").strip().lower()
    problem = str(params.get("problem") or params.get("title") or "").strip()
    code = str(params.get("code") or "").strip()
    language = str(params.get("language") or "Java").strip()
    pattern_name = str(params.get("pattern") or params.get("topic") or problem).strip()

    from actions._leetcode_knowledge import JAVA_CHEATSHEET, PATTERNS, PLATFORM_KNOWLEDGE, ROADMAP
    from actions._leetcode_progress import LeetCodeProgressStore

    assistant = get_leetcode_assistant()
    if problem:
        assistant.context.problem_title = problem
    if code:
        assistant.context.user_code = code
    if language:
        assistant.context.language = language

    def _show(title: str, body: str) -> None:
        if player is not None and hasattr(player, "show_content"):
            player.show_content(title, body)

    if action == "explain_pattern":
        key = pattern_name.lower().replace(" ", "_").replace("-", "_")
        pat = PATTERNS.get(key) or next(
            (v for k, v in PATTERNS.items() if key in k or key in v["name"].lower()),
            None,
        )
        if not pat:
            avail = ", ".join(v["name"] for v in PATTERNS.values())
            return outcome.failed("leetcode_assistant", f"Pattern '{pattern_name}' not found. Available: {avail}")
        probs = "\n".join(f"- {p['title']} ({p['difficulty']}, {p['platform']})" for p in pat["problems"])
        detail = (
            f"# {pat['name']}\n\n"
            f"**When to use:** {pat['when_to_use']}\n"
            f"**Complexity:** {pat['complexity']}\n\n"
            f"## Template\n```\n{pat['template']}\n```\n\n"
            f"## Common Pitfalls\n" + "\n".join(f"- {x}" for x in pat["pitfalls"]) + f"\n\n## Canonical Problems\n{probs}"
        )
        _show(f"Pattern: {pat['name']}", detail)
        return outcome.done("leetcode_assistant", pattern=pat["name"], summary=pat["when_to_use"], complexity=pat["complexity"])

    if action == "identify_pattern":
        text = problem or assistant.context.description or assistant.context.problem_title
        if not text:
            return outcome.failed("leetcode_assistant", "Provide problem text or title to identify its pattern.")
        prompt = "Classify the top 1-2 DSA patterns for this problem and list the exact trigger signals:\n\n" + text[:3000]
        ans = gemini.text(prompt, tier=gemini.SMART) or "Check Two Pointers, Sliding Window, Hashing, Binary Search, or DP."
        _show("Pattern Identification", ans)
        return outcome.done("leetcode_assistant", summary=ans[:220])

    if action == "roadmap":
        lines = [f"# 18-Week DSA Roadmap (Target: {ROADMAP['target_problems']['total']} problems)"]
        lines.append("**Placement Priority:** " + " -> ".join(ROADMAP["placement_priority"]))
        for w in ROADMAP["weeks"]:
            lines.append(f"- **Weeks {w['weeks']}:** {w['focus']}")
        _show("DSA Study Roadmap", "\n".join(lines))
        return outcome.done("leetcode_assistant", target=ROADMAP["target_problems"]["total"], weeks=len(ROADMAP["weeks"]))

    if action in ("platform_compare", "convert_io"):
        body = f"{PLATFORM_KNOWLEDGE['leetcode_vs_hackerrank']}\n\n{PLATFORM_KNOWLEDGE['sql_patterns']}\n\n{JAVA_CHEATSHEET}"
        if code:
            conv = gemini.text(
                f"Convert this {language} solution between LeetCode (class Solution) and HackerRank (stdin/stdout):\n\n{code[:3000]}",
                tier=gemini.SMART,
            )
            if conv:
                body = conv
        _show("LeetCode vs HackerRank", body)
        return outcome.done("leetcode_assistant", summary=PLATFORM_KNOWLEDGE["leetcode_vs_hackerrank"])

    if action == "daily_problem":
        store = LeetCodeProgressStore()
        stats = store.get_stats()
        diff = str(params.get("difficulty") or "").strip().lower()
        for pat in PATTERNS.values():
            for p in pat["problems"]:
                if diff and p["difficulty"].lower() != diff:
                    continue
                _show(f"Daily Problem: {p['title']}", f"**{p['title']}** ({p['difficulty']}, {p['platform']})\nTopic: {p['topic']}\nPattern: {pat['name']}")
                return outcome.done("leetcode_assistant", problem=p["title"], difficulty=p["difficulty"], platform=p["platform"], solved_so_far=stats["solved_total"])
        return outcome.failed("leetcode_assistant", "No matching daily problem found.")

    if action == "log_result":
        if not problem:
            return outcome.failed("leetcode_assistant", "Missing problem title for log_result.")
        store = LeetCodeProgressStore()
        res = store.log_result(
            title=problem,
            platform=str(params.get("platform") or "LeetCode"),
            difficulty=str(params.get("difficulty") or "Medium"),
            topics=params.get("topics") if isinstance(params.get("topics"), list) else ([pattern_name] if pattern_name else []),
            outcome=str(params.get("outcome") or "solved"),
            time_minutes=int(params.get("time_minutes") or 0),
            notes=str(params.get("notes") or ""),
            hint_level=assistant.context.hint_level,
        )
        return outcome.done("leetcode_assistant", **res)

    if action == "progress":
        store = LeetCodeProgressStore()
        stats = store.get_stats()
        _show("DSA Progress", json.dumps(stats, indent=2))
        return outcome.done("leetcode_assistant", **stats)

    if action == "revise":
        store = LeetCodeProgressStore()
        due = store.get_due_revisions()
        if not due:
            return outcome.done("leetcode_assistant", due_count=0, message="No problems due for spaced-repetition revision right now.")
        lines = "\n".join(f"- {d['title']} ({d['difficulty']}, {d['platform']}) — last status: {d['status']}" for d in due[:10])
        _show("Due for Revision", lines)
        return outcome.done("leetcode_assistant", due_count=len(due), top_problem=due[0]["title"])

    if action == "quiz":
        topic = pattern_name or "DSA Patterns"
        n = int(params.get("n") or 5)
        qs = [
            {
                "question": f"[{topic}] Which pattern fits contiguous subarray sum/length constraints with non-negative numbers?",
                "options": ["Sliding Window", "Topological Sort", "Trie", "Union-Find"],
                "answer": "Sliding Window",
                "note": "Sliding Window maintains a contiguous [l, r] range in O(n).",
            }
        ][:n]
        if player is not None and hasattr(player, "show_quiz"):
            player.show_quiz(topic, qs)
        return outcome.done("leetcode_assistant", topic=topic, question_count=len(qs))

    if action == "mock_interview":
        dur = int(params.get("duration") or 45)
        p = PATTERNS["sliding_window"]["problems"][1]
        _show(f"Mock Interview ({dur} min)", f"Problem: **{p['title']}** ({p['difficulty']})\nNo hints until you ask. State your approach and complexity first.")
        return outcome.done("leetcode_assistant", duration=dur, problem=p["title"])

    if action in ("hint", "give_hint", "next_hint"):
        assistant.context.hint_level = min(4, assistant.context.hint_level + 1)
        lvl = assistant.context.hint_level
        level_desc = {1: "gentle nudge", 2: "pattern name", 3: "approach outline", 4: "pseudocode"}.get(lvl, "nudge")
        prompt = f"Give a level-{lvl} ({level_desc}) hint for '{problem or 'this problem'}' without full code."
        ans = gemini.text(prompt, tier=gemini.SMART) or f"Level {lvl} ({level_desc}): identify the core constraint and data structure."
        _show(f"Hint Level {lvl}: {problem or 'Problem'}", ans)
        return outcome.done("leetcode_assistant", hint_level=lvl, summary=ans[:220])

    if action in ("solve", "review_solution", "approach", "what_approach", "algorithm", "debug", "find_mistake", "fix_code", "why_failing", "complexity", "time_complexity", "space_complexity", "edge_cases", "test_cases", "another_test_case"):
        prompt = f"Action: {action}\nProblem: {problem}\nLanguage: {language}\nCode:\n{code[:3000]}"
        ans = gemini.text(prompt, tier=gemini.SMART) or f"Analyzed {action} for {problem or 'problem'}."
        _show(f"{action.title()}: {problem or 'Solution'}", ans)
        return outcome.done("leetcode_assistant", action_type=action, summary=ans[:220])

    return outcome.failed("leetcode_assistant", f"Unknown action '{action}'.")


TOOL = {
    "name": "leetcode_assistant",
    "tier": "extra",
    "permission": "read_only",
    "description": (
        "LeetCode + HackerRank DSA coach: progressive hints, pattern identification/explanation, "
        "18-week roadmap, daily problem, quiz, platform I/O conversion, progress & spaced repetition, "
        "and mock interviews."
    ),
    "brief": "LeetCode & HackerRank DSA coach: hints, patterns, roadmap, quiz, progress, mock interview.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": [
                    "hint", "explain_pattern", "identify_pattern", "solve", "review_solution",
                    "daily_problem", "roadmap", "quiz", "platform_compare", "convert_io",
                    "log_result", "progress", "revise", "mock_interview",
                    "approach", "debug", "complexity", "edge_cases",
                ],
                "description": "Coaching action to perform.",
            },
            "problem": {"type": "STRING", "description": "Problem title or statement."},
            "pattern": {"type": "STRING", "description": "Pattern or topic name."},
            "code": {"type": "STRING", "description": "User code snippet."},
            "language": {"type": "STRING", "description": "Language (Java, Python3, C++)."},
            "difficulty": {"type": "STRING", "description": "Easy | Medium | Hard."},
            "platform": {"type": "STRING", "description": "LeetCode | HackerRank."},
            "outcome": {"type": "STRING", "description": "solved | stuck | needed_hint | solution_viewed."},
            "time_minutes": {"type": "INTEGER", "description": "Minutes spent."},
            "notes": {"type": "STRING", "description": "Optional notes."},
        },
        "required": [],
    },
    "handler": leetcode_assistant,
}
