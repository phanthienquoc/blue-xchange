import unittest

from app.config import Settings
from app.db_config import merge

BASE = Settings(
    TG_API_ID=1, TG_API_HASH="h", TG_SESSION="s", TG_LISTEN_CHAT_ID="",
    FORWARD_SOURCE_IDS=[-1], HISTORY_CLONE_SOURCE_IDS=[-1], TRADING_TARGET_ID="-5",
)


class DbConfigTest(unittest.TestCase):
    def test_table_overrides_environment_and_the_rest_stays(self):
        result = merge(BASE, {
            "FORWARD_SOURCE_IDS": ["-2"], "FORWARD_ROUTE_MAP": {"-2": -3},
            "KNOWLEDGE_KEYWORDS": [" Fed "], "ENABLE_HISTORY_CLONE": True,
        })
        self.assertEqual(result.FORWARD_ROUTE_MAP, {"-2": "-3"})
        self.assertEqual(result.FORWARD_SOURCE_IDS, [-2])
        self.assertEqual(result.HISTORY_CLONE_SOURCE_IDS, [-2])
        self.assertEqual(result.KNOWLEDGE_KEYWORDS, ["fed"])
        self.assertEqual(result.TRADING_TARGET_ID, "-5")
        self.assertEqual(merge(BASE, {}), BASE)

    def test_bad_rows_are_refused(self):
        for values in (
            {"TG_SESSION": "/tmp/x"}, {"FORWARD_SOURCE_ID": [-1]},
            {"FORWARD_SOURCE_IDS": "abc"}, {"FORWARD_SOURCE_IDS": None},
            {"FORWARD_ROUTE_MAP": {"-1": "@name"}}, {"TRADING_TARGET_ID": "x"},
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                merge(BASE, values)


if __name__ == "__main__":
    unittest.main()
