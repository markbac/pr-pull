import unittest

from pr_pull.post import check_draft


class CheckDraft(unittest.TestCase):
    def ok(self, d):
        self.assertIsNone(check_draft(d), d)

    def bad(self, d):
        self.assertIsNotNone(check_draft(d), d)

    def test_valid(self):
        self.ok({"kind": "reply", "threadId": 7, "text": "hi"})
        self.ok({"kind": "reply", "threadId": 7, "text": "", "status": "fixed"})
        self.ok({"kind": "new", "path": None, "text": "general"})
        self.ok({"kind": "new", "path": "/a.c", "text": "file", "iter": 2})
        self.ok({"kind": "new", "path": "/a.c", "line": 3, "endLine": 5, "text": "range", "iter": 2})

    def test_invalid(self):
        self.bad("nope")
        self.bad({"kind": "other", "text": "x"})
        self.bad({"kind": "reply", "threadId": "7", "text": "x"})
        self.bad({"kind": "reply", "threadId": 7, "text": " "})
        self.bad({"kind": "reply", "threadId": 7, "text": "x", "status": "bogus"})
        self.bad({"kind": "new", "path": "a.c", "text": "x", "iter": 1})
        self.bad({"kind": "new", "path": "/a.c", "line": 0, "text": "x", "iter": 1})
        self.bad({"kind": "new", "path": "/a.c", "line": 5, "endLine": 2, "text": "x", "iter": 1})
        self.bad({"kind": "new", "path": "/a.c", "text": "x"})


if __name__ == "__main__":
    unittest.main()
