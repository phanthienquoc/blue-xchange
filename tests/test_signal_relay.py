import unittest

from app.signal_relay import NotASignal, to_tce_signal


class SignalRelayTest(unittest.TestCase):
    def check(self, text, side, entry, tp, sl):
        self.assertEqual(to_tce_signal(text), f"XAUUSD {side}\nENTRY {entry}\nTP {tp}\nSL {sl}")

    def test_formats(self):
        self.check("#XAUUSD SELL 4872_75\n\nTP 4868\nTP 4864\nTP 4860\n\nSL 4885", "SELL", 4875, 4864, 4885)
        self.check("XAUUSD BUY 4872-75\nTP 4880\nSL 4860", "BUY", 4872, 4880, 4860)
        self.check("**GOLD BUY NOW** 4300 - 4297\nTP1: 4305\nTP2: 4310.5\nSL: 4290", "BUY", 4297, 4310.5, 4290)
        self.check("XAU/USD SELL LIMIT\nEntry: 4350.25\nTP 4340\nStop loss 4360", "SELL", 4350.25, 4340, 4360)
        self.check("SELL GOLD 4350 TP 4340 SL 4360", "SELL", 4350, 4340, 4360)

    def test_everything_unclear_is_skipped(self):
        for text in (
            "",
            "Good morning traders",
            "EURUSD SELL 1.0850\nTP 1.0800\nSL 1.0900",
            "EURUSD SELL 1.0850\nTP 1.0800\nSL 1.0900\nGold later",
            "XAUUSD BUY 4300\nTP 4310",
            "XAUUSD BUY 4300\nSL 4290",
            "XAUUSD BUY\nTP 4310\nSL 4290",
            "XAUUSD BUY 4300\nTP 4290\nSL 4310",
            "XAUUSD BUY 4300\nTP 4305\nTP 4295\nSL 4290",
            "XAUUSD BUY 4300\nTP 43100\nSL 4290",
            "XAUUSD BUY 4300\nTP 4310\nSL 4290\nSL 4280",
            "XAUUSD BUY 4300 TP1 4305 hit, SL 4290",
            "XAUUSD BUY 4300 or SELL 4310\nTP 4320\nSL 4290",
        ):
            with self.subTest(text=text), self.assertRaises(NotASignal):
                to_tce_signal(text)


if __name__ == "__main__":
    unittest.main()
