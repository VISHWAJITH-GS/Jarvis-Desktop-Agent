"""
actions/_leetcode_knowledge.py — Offline DSA patterns, topics, 18-week roadmap,
Java/Python/C++ cheatsheets, and LeetCode vs HackerRank platform knowledge.
"""

from __future__ import annotations

PATTERNS: dict[str, dict] = {
    "two_pointers": {
        "name": "Two Pointers",
        "when_to_use": "Sorted array/string, pair sum, palindrome, partitioning, or removing duplicates in-place.",
        "template": "l, r = 0, len(a) - 1\nwhile l < r:\n    # check condition and move l += 1 or r -= 1",
        "complexity": "Time: O(n), Space: O(1)",
        "pitfalls": ["Forgetting to sort first when order doesn't matter", "Infinite loop when neither pointer moves", "Duplicate skipping off-by-one"],
        "problems": [
            {"title": "Two Sum II - Input Array Is Sorted", "difficulty": "Medium", "platform": "LeetCode", "topic": "Arrays"},
            {"title": "Valid Palindrome", "difficulty": "Easy", "platform": "LeetCode", "topic": "Strings"},
            {"title": "3Sum", "difficulty": "Medium", "platform": "LeetCode", "topic": "Arrays"},
            {"title": "Container With Most Water", "difficulty": "Medium", "platform": "LeetCode", "topic": "Arrays"},
            {"title": "Trapping Rain Water", "difficulty": "Hard", "platform": "LeetCode", "topic": "Arrays"},
        ],
    },
    "sliding_window": {
        "name": "Sliding Window",
        "when_to_use": "Contiguous subarray/substring with max/min/count/exact-k constraint.",
        "template": "l = 0\nfor r, x in enumerate(a):\n    # add x to window\n    while invalid():\n        # remove a[l]; l += 1\n    ans = max(ans, r - l + 1)",
        "complexity": "Time: O(n), Space: O(k)",
        "pitfalls": ["Using sliding window when negatives exist for sum targets", "Updating answer before shrinking invalid window"],
        "problems": [
            {"title": "Best Time to Buy and Sell Stock", "difficulty": "Easy", "platform": "LeetCode", "topic": "Arrays"},
            {"title": "Longest Substring Without Repeating Characters", "difficulty": "Medium", "platform": "LeetCode", "topic": "Strings"},
            {"title": "Longest Repeating Character Replacement", "difficulty": "Medium", "platform": "LeetCode", "topic": "Strings"},
            {"title": "Minimum Window Substring", "difficulty": "Hard", "platform": "LeetCode", "topic": "Strings"},
            {"title": "Permutation in String", "difficulty": "Medium", "platform": "LeetCode", "topic": "Strings"},
        ],
    },
    "prefix_sum": {
        "name": "Prefix Sum",
        "when_to_use": "Range sum queries, subarray sum equals k, 2D matrix region sum.",
        "template": "pref = {0: 1}\ncur = ans = 0\nfor x in a:\n    cur += x\n    ans += pref.get(cur - k, 0)\n    pref[cur] = pref.get(cur, 0) + 1",
        "complexity": "Time: O(n), Space: O(n)",
        "pitfalls": ["Forgetting {0: 1} base case", "Integer overflow in Java/C++"],
        "problems": [
            {"title": "Subarray Sum Equals K", "difficulty": "Medium", "platform": "LeetCode", "topic": "Arrays"},
            {"title": "Range Sum Query - Immutable", "difficulty": "Easy", "platform": "LeetCode", "topic": "Arrays"},
            {"title": "Product of Array Except Self", "difficulty": "Medium", "platform": "LeetCode", "topic": "Arrays"},
            {"title": "Contiguous Array", "difficulty": "Medium", "platform": "LeetCode", "topic": "Hashing"},
            {"title": "Subarray Sums Divisible by K", "difficulty": "Medium", "platform": "LeetCode", "topic": "Arrays"},
        ],
    },
    "hashing": {
        "name": "Hashing",
        "when_to_use": "O(1) lookup, frequency counting, grouping anagrams, cycle/duplicate detection.",
        "template": "seen = {}\nfor i, x in enumerate(a):\n    if target - x in seen:\n        return [seen[target - x], i]\n    seen[x] = i",
        "complexity": "Time: O(n), Space: O(n)",
        "pitfalls": ["Using mutable keys", "Hash collision worst-case in adversarial tests"],
        "problems": [
            {"title": "Two Sum", "difficulty": "Easy", "platform": "LeetCode", "topic": "Hashing"},
            {"title": "Group Anagrams", "difficulty": "Medium", "platform": "LeetCode", "topic": "Hashing"},
            {"title": "Top K Frequent Elements", "difficulty": "Medium", "platform": "LeetCode", "topic": "Hashing"},
            {"title": "Longest Consecutive Sequence", "difficulty": "Medium", "platform": "LeetCode", "topic": "Hashing"},
            {"title": "Ransom Note", "difficulty": "Easy", "platform": "HackerRank", "topic": "Hashing"},
        ],
    },
    "fast_slow_pointers": {
        "name": "Fast & Slow Pointers",
        "when_to_use": "Linked list cycle detection, middle node, happy number, duplicate in 1..n array.",
        "template": "slow = fast = head\nwhile fast and fast.next:\n    slow = slow.next\n    fast = fast.next.next\n    if slow == fast: break",
        "complexity": "Time: O(n), Space: O(1)",
        "pitfalls": ["Null pointer on fast.next when fast is None", "Forgetting phase 2 to find cycle entry"],
        "problems": [
            {"title": "Linked List Cycle", "difficulty": "Easy", "platform": "LeetCode", "topic": "Linked List"},
            {"title": "Linked List Cycle II", "difficulty": "Medium", "platform": "LeetCode", "topic": "Linked List"},
            {"title": "Middle of the Linked List", "difficulty": "Easy", "platform": "LeetCode", "topic": "Linked List"},
            {"title": "Find the Duplicate Number", "difficulty": "Medium", "platform": "LeetCode", "topic": "Arrays"},
            {"title": "Reorder List", "difficulty": "Medium", "platform": "LeetCode", "topic": "Linked List"},
        ],
    },
    "binary_search": {
        "name": "Binary Search (incl. on Answer)",
        "when_to_use": "Sorted array, rotated sorted array, or monotonic predicate f(x) -> bool (min/max feasible).",
        "template": "l, r = lo, hi\nwhile l < r:\n    mid = l + (r - l) // 2\n    if ok(mid): r = mid\n    else: l = mid + 1\nreturn l",
        "complexity": "Time: O(log n) or O(n log R), Space: O(1)",
        "pitfalls": ["Infinite loop with l = mid when mid = (l+r)//2", "Overflow in (l+r)//2 in Java/C++"],
        "problems": [
            {"title": "Binary Search", "difficulty": "Easy", "platform": "LeetCode", "topic": "Binary Search"},
            {"title": "Search in Rotated Sorted Array", "difficulty": "Medium", "platform": "LeetCode", "topic": "Binary Search"},
            {"title": "Koko Eating Bananas", "difficulty": "Medium", "platform": "LeetCode", "topic": "Binary Search"},
            {"title": "Find Minimum in Rotated Sorted Array", "difficulty": "Medium", "platform": "LeetCode", "topic": "Binary Search"},
            {"title": "Median of Two Sorted Arrays", "difficulty": "Hard", "platform": "LeetCode", "topic": "Binary Search"},
        ],
    },
    "monotonic_stack": {
        "name": "Monotonic Stack / Queue",
        "when_to_use": "Next greater/smaller element, histogram area, sliding window maximum.",
        "template": "st = []\nfor i, x in enumerate(a):\n    while st and a[st[-1]] < x:\n        idx = st.pop()\n        ans[idx] = i - idx\n    st.append(i)",
        "complexity": "Time: O(n), Space: O(n)",
        "pitfalls": ["Storing values instead of indices", "Wrong comparison (< vs <=) for duplicates"],
        "problems": [
            {"title": "Daily Temperatures", "difficulty": "Medium", "platform": "LeetCode", "topic": "Stack"},
            {"title": "Valid Parentheses", "difficulty": "Easy", "platform": "LeetCode", "topic": "Stack"},
            {"title": "Largest Rectangle in Histogram", "difficulty": "Hard", "platform": "LeetCode", "topic": "Stack"},
            {"title": "Sliding Window Maximum", "difficulty": "Hard", "platform": "LeetCode", "topic": "Queue/Deque"},
            {"title": "Car Fleet", "difficulty": "Medium", "platform": "LeetCode", "topic": "Stack"},
        ],
    },
    "bfs": {
        "name": "BFS (Breadth-First Search)",
        "when_to_use": "Shortest path in unweighted graph/grid, level-order tree traversal, multi-source spread.",
        "template": "q = deque([start]); seen = {start}\nwhile q:\n    for _ in range(len(q)):\n        u = q.popleft()\n        for v in adj[u]:\n            if v not in seen: seen.add(v); q.append(v)",
        "complexity": "Time: O(V + E), Space: O(V)",
        "pitfalls": ["Marking visited on pop instead of push (causes duplicates in queue)"],
        "problems": [
            {"title": "Binary Tree Level Order Traversal", "difficulty": "Medium", "platform": "LeetCode", "topic": "Trees"},
            {"title": "Rotting Oranges", "difficulty": "Medium", "platform": "LeetCode", "topic": "Graphs"},
            {"title": "Word Ladder", "difficulty": "Hard", "platform": "LeetCode", "topic": "Graphs"},
            {"title": "Shortest Path in Binary Matrix", "difficulty": "Medium", "platform": "LeetCode", "topic": "Graphs"},
            {"title": "BFS: Shortest Reach in a Graph", "difficulty": "Medium", "platform": "HackerRank", "topic": "Graphs"},
        ],
    },
    "dfs": {
        "name": "DFS (Depth-First Search)",
        "when_to_use": "Connected components, tree traversals, cycle detection, path existence.",
        "template": "def dfs(u):\n    seen.add(u)\n    for v in adj[u]:\n        if v not in seen: dfs(v)",
        "complexity": "Time: O(V + E), Space: O(V)",
        "pitfalls": ["Recursion depth limit in Python (use sys.setrecursionlimit or iterative stack)"],
        "problems": [
            {"title": "Number of Islands", "difficulty": "Medium", "platform": "LeetCode", "topic": "Graphs"},
            {"title": "Clone Graph", "difficulty": "Medium", "platform": "LeetCode", "topic": "Graphs"},
            {"title": "Max Area of Island", "difficulty": "Medium", "platform": "LeetCode", "topic": "Graphs"},
            {"title": "Invert Binary Tree", "difficulty": "Easy", "platform": "LeetCode", "topic": "Trees"},
            {"title": "Diameter of Binary Tree", "difficulty": "Easy", "platform": "LeetCode", "topic": "Trees"},
        ],
    },
    "backtracking": {
        "name": "Backtracking",
        "when_to_use": "Generate all subsets, permutations, combinations, N-Queens, word search.",
        "template": "def bt(i, path):\n    if done(i): res.append(path[:]); return\n    for choice in choices(i):\n        path.append(choice); bt(i + 1, path); path.pop()",
        "complexity": "Time: Exponential O(2^n) or O(n!), Space: O(n)",
        "pitfalls": ["Appending reference to path instead of path[:]", "Missing pruning/dedup sort"],
        "problems": [
            {"title": "Subsets", "difficulty": "Medium", "platform": "LeetCode", "topic": "Recursion/Backtracking"},
            {"title": "Combination Sum", "difficulty": "Medium", "platform": "LeetCode", "topic": "Recursion/Backtracking"},
            {"title": "Permutations", "difficulty": "Medium", "platform": "LeetCode", "topic": "Recursion/Backtracking"},
            {"title": "Word Search", "difficulty": "Medium", "platform": "LeetCode", "topic": "Recursion/Backtracking"},
            {"title": "N-Queens", "difficulty": "Hard", "platform": "LeetCode", "topic": "Recursion/Backtracking"},
        ],
    },
    "greedy": {
        "name": "Greedy",
        "when_to_use": "Interval scheduling, jump game, gas station, Huffman/exchange argument.",
        "template": "# Sort by key (e.g. end time), greedily pick locally optimal feasible choice",
        "complexity": "Time: O(n log n), Space: O(1) or O(n)",
        "pitfalls": ["Assuming greedy works without proving exchange argument (e.g. coin change)"],
        "problems": [
            {"title": "Maximum Subarray", "difficulty": "Medium", "platform": "LeetCode", "topic": "Greedy"},
            {"title": "Jump Game", "difficulty": "Medium", "platform": "LeetCode", "topic": "Greedy"},
            {"title": "Gas Station", "difficulty": "Medium", "platform": "LeetCode", "topic": "Greedy"},
            {"title": "Hand of Straights", "difficulty": "Medium", "platform": "LeetCode", "topic": "Greedy"},
            {"title": "Greedy Florist", "difficulty": "Medium", "platform": "HackerRank", "topic": "Greedy"},
        ],
    },
    "dp": {
        "name": "Dynamic Programming",
        "when_to_use": "Overlapping subproblems + optimal substructure: count ways, min/max cost, knapsack, LCS/LIS.",
        "template": "dp = [0] * (n + 1)\nfor i in range(1, n + 1):\n    dp[i] = transition(dp, i)",
        "complexity": "Time: O(states * transitions), Space: O(states)",
        "pitfalls": ["Wrong base cases", "Iterating knapsack capacity in wrong direction (0/1 vs unbounded)"],
        "problems": [
            {"title": "Climbing Stairs", "difficulty": "Easy", "platform": "LeetCode", "topic": "DP"},
            {"title": "House Robber", "difficulty": "Medium", "platform": "LeetCode", "topic": "DP"},
            {"title": "Coin Change", "difficulty": "Medium", "platform": "LeetCode", "topic": "DP"},
            {"title": "Longest Increasing Subsequence", "difficulty": "Medium", "platform": "LeetCode", "topic": "DP"},
            {"title": "Edit Distance", "difficulty": "Medium", "platform": "LeetCode", "topic": "DP"},
        ],
    },
    "union_find": {
        "name": "Union-Find (DSU)",
        "when_to_use": "Dynamic connectivity, cycle in undirected graph, Kruskal MST, accounts merge.",
        "template": "def find(x):\n    if p[x] != x: p[x] = find(p[x])\n    return p[x]\ndef union(a, b):\n    ra, rb = find(a), find(b)\n    if ra != rb: p[rb] = ra",
        "complexity": "Time: O(alpha(n)) amortized, Space: O(n)",
        "pitfalls": ["Forgetting path compression or union by rank"],
        "problems": [
            {"title": "Redundant Connection", "difficulty": "Medium", "platform": "LeetCode", "topic": "Graphs"},
            {"title": "Number of Connected Components in an Undirected Graph", "difficulty": "Medium", "platform": "LeetCode", "topic": "Graphs"},
            {"title": "Accounts Merge", "difficulty": "Medium", "platform": "LeetCode", "topic": "Graphs"},
            {"title": "Min Cost to Connect All Points", "difficulty": "Medium", "platform": "LeetCode", "topic": "Graphs"},
            {"title": "Components in a graph", "difficulty": "Medium", "platform": "HackerRank", "topic": "Graphs"},
        ],
    },
    "topological_sort": {
        "name": "Topological Sort",
        "when_to_use": "DAG dependency ordering, course schedule, build order.",
        "template": "q = deque([u for u in range(n) if indeg[u] == 0])\nwhile q:\n    u = q.popleft(); order.append(u)\n    for v in adj[u]:\n        indeg[v] -= 1\n        if indeg[v] == 0: q.append(v)",
        "complexity": "Time: O(V + E), Space: O(V + E)",
        "pitfalls": ["Not checking len(order) == n for cycle detection"],
        "problems": [
            {"title": "Course Schedule", "difficulty": "Medium", "platform": "LeetCode", "topic": "Graphs"},
            {"title": "Course Schedule II", "difficulty": "Medium", "platform": "LeetCode", "topic": "Graphs"},
            {"title": "Alien Dictionary", "difficulty": "Hard", "platform": "LeetCode", "topic": "Graphs"},
            {"title": "Parallel Courses", "difficulty": "Medium", "platform": "LeetCode", "topic": "Graphs"},
            {"title": "Find Eventual Safe States", "difficulty": "Medium", "platform": "LeetCode", "topic": "Graphs"},
        ],
    },
    "heap": {
        "name": "Heap / Top-K",
        "when_to_use": "Kth largest/smallest, merge K sorted lists, running median, scheduling.",
        "template": "import heapq\nh = []\nfor x in a:\n    heapq.heappush(h, x)\n    if len(h) > k: heapq.heappop(h)",
        "complexity": "Time: O(n log k), Space: O(k)",
        "pitfalls": ["Python heapq is min-heap only (negate for max-heap)"],
        "problems": [
            {"title": "Kth Largest Element in an Array", "difficulty": "Medium", "platform": "LeetCode", "topic": "Heap"},
            {"title": "Merge k Sorted Lists", "difficulty": "Hard", "platform": "LeetCode", "topic": "Heap"},
            {"title": "Find Median from Data Stream", "difficulty": "Hard", "platform": "LeetCode", "topic": "Heap"},
            {"title": "Task Scheduler", "difficulty": "Medium", "platform": "LeetCode", "topic": "Heap"},
            {"title": "Jesse and Cookies", "difficulty": "Easy", "platform": "HackerRank", "topic": "Heap"},
        ],
    },
    "trie": {
        "name": "Trie (Prefix Tree)",
        "when_to_use": "Prefix matching, autocomplete, word dictionary with wildcards.",
        "template": "node = root\nfor ch in word:\n    node = node.children.setdefault(ch, TrieNode())\nnode.is_end = True",
        "complexity": "Time: O(L) per word, Space: O(total chars)",
        "pitfalls": ["Forgetting is_end flag"],
        "problems": [
            {"title": "Implement Trie (Prefix Tree)", "difficulty": "Medium", "platform": "LeetCode", "topic": "Trie"},
            {"title": "Design Add and Search Words Data Structure", "difficulty": "Medium", "platform": "LeetCode", "topic": "Trie"},
            {"title": "Word Search II", "difficulty": "Hard", "platform": "LeetCode", "topic": "Trie"},
            {"title": "Replace Words", "difficulty": "Medium", "platform": "LeetCode", "topic": "Trie"},
            {"title": "Contacts", "difficulty": "Medium", "platform": "HackerRank", "topic": "Trie"},
        ],
    },
    "bit_manipulation": {
        "name": "Bit Manipulation",
        "when_to_use": "Single number (XOR), subsets bitmask, power of two, counting set bits.",
        "template": "ans = 0\nfor x in a: ans ^= x",
        "complexity": "Time: O(n), Space: O(1)",
        "pitfalls": ["Operator precedence of & | ^ vs == in C++/Java/Python"],
        "problems": [
            {"title": "Single Number", "difficulty": "Easy", "platform": "LeetCode", "topic": "Bit Manipulation"},
            {"title": "Number of 1 Bits", "difficulty": "Easy", "platform": "LeetCode", "topic": "Bit Manipulation"},
            {"title": "Counting Bits", "difficulty": "Easy", "platform": "LeetCode", "topic": "Bit Manipulation"},
            {"title": "Missing Number", "difficulty": "Easy", "platform": "LeetCode", "topic": "Bit Manipulation"},
            {"title": "Lonely Integer", "difficulty": "Easy", "platform": "HackerRank", "topic": "Bit Manipulation"},
        ],
    },
    "intervals": {
        "name": "Intervals",
        "when_to_use": "Merge overlapping intervals, meeting rooms, insert interval.",
        "template": "intervals.sort(key=lambda x: x[0])\nmerged = [intervals[0]]\nfor s, e in intervals[1:]:\n    if s <= merged[-1][1]: merged[-1][1] = max(merged[-1][1], e)\n    else: merged.append([s, e])",
        "complexity": "Time: O(n log n), Space: O(n)",
        "pitfalls": ["Sorting by start vs end depending on merge vs scheduling"],
        "problems": [
            {"title": "Merge Intervals", "difficulty": "Medium", "platform": "LeetCode", "topic": "Intervals"},
            {"title": "Insert Interval", "difficulty": "Medium", "platform": "LeetCode", "topic": "Intervals"},
            {"title": "Non-overlapping Intervals", "difficulty": "Medium", "platform": "LeetCode", "topic": "Intervals"},
            {"title": "Meeting Rooms", "difficulty": "Easy", "platform": "LeetCode", "topic": "Intervals"},
            {"title": "Meeting Rooms II", "difficulty": "Medium", "platform": "LeetCode", "topic": "Intervals"},
        ],
    },
}

TOPICS = [
    "Arrays", "Strings", "Linked List", "Stack", "Queue/Deque", "Hashing",
    "Binary Search", "Trees", "BST", "Heap", "Trie", "Graphs",
    "Recursion/Backtracking", "Greedy", "DP", "Bit Manipulation",
    "Advanced DS", "Advanced Strings", "Math", "SQL",
]

ROADMAP = {
    "target_problems": {"total": 280, "easy": 80, "medium": 150, "hard": 50},
    "placement_priority": [
        "Arrays + Strings",
        "Hashing / Two Pointers / Sliding Window",
        "Binary Search",
        "Trees + Graphs",
        "Dynamic Programming",
    ],
    "weeks": [
        {"weeks": "1-2", "focus": "Fundamentals: Arrays, Strings, Math, Time/Space Complexity"},
        {"weeks": "3-4", "focus": "Two Pointers, Sliding Window, Prefix Sum, Hashing"},
        {"weeks": "5-6", "focus": "Linear DS: Linked List, Stack, Monotonic Stack, Queue/Deque"},
        {"weeks": "7-8", "focus": "Binary Search (incl. on Answer), Trees, BST, Heap"},
        {"weeks": "9-10", "focus": "Recursion & Backtracking"},
        {"weeks": "11-12", "focus": "Graphs: BFS, DFS, Topological Sort, Dijkstra, DSU"},
        {"weeks": "13-15", "focus": "Dynamic Programming: 1D -> 2D -> Knapsack -> Subsequences -> Grid"},
        {"weeks": "16-18", "focus": "Greedy, Trie, Bit Manipulation, Intervals, Segment Tree"},
    ],
}

JAVA_CHEATSHEET = """Java DSA Collections Cheatsheet:
- Stack / Queue: Deque<Integer> st = new ArrayDeque<>(); (push/pop/peek, offer/poll)
- Heap: PriorityQueue<Integer> pq = new PriorityQueue<>(); (max-heap: Collections.reverseOrder())
- Map/Set: HashMap<K,V>, HashSet<T>, TreeMap<K,V>, TreeSet<T>
- Strings: StringBuilder sb = new StringBuilder();
- Utils: Arrays.sort(arr), Collections.sort(list, Comparator.comparingInt(...))
"""

PLATFORM_KNOWLEDGE = {
    "leetcode_vs_hackerrank": (
        "LeetCode uses function-signature (class Solution) with hidden tests and Easy/Medium/Hard tiers. "
        "HackerRank uses full stdin/stdout programs (Scanner/BufferedReader in Java, sys.stdin in Python) "
        "across Problem Solving, SQL, 30 Days of Code, and Interview Preparation Kit."
    ),
    "sql_patterns": (
        "SQL Patterns (LeetCode SQL 50 & HackerRank SQL): "
        "INNER/LEFT JOIN, GROUP BY + HAVING, Window Functions (ROW_NUMBER, RANK, DENSE_RANK, LAG/LEAD), "
        "Self-Joins, and CTEs (WITH cte AS (...))."
    ),
}
