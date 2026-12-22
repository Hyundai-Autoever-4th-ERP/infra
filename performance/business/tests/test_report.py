import unittest
from analysis.report import distribution, reconcile


def empty():
    return {
        "stock": ["WH-HQ-001|LT-1|10|0"],
        "moves": [],
        "reserved": [],
        "so": [],
        "po": [],
        "outbox": {},
    }


class Audit(unittest.TestCase):
    def test_receipt(self):
        end = empty()
        end.update(
            so=["SO-1|BR|RECEIVED|LT-1|3"],
            stock=["WH-HQ-001|LT-1|7|0", "BR|LT-1|3|0"],
            moves=["SO-1|LT-1|WH-HQ-001|-3", "SO-1|LT-1|BR|3"],
        )
        check = reconcile(empty(), end)
        for k in ["extra", "missing", "stock_delta"]:
            self.assertFalse(check[k])
        end["moves"].append(end["moves"][1])
        self.assertEqual(len(reconcile(empty(), end)["extra"]), 1)

    def test_overbooking(self):
        end = empty()
        end.update(
            so=["SO-2|BR|APPROVED|LT-1|7", "SO-3|BR|REQUESTED|LT-1|7"],
            stock=["WH-HQ-001|LT-1|10|14"],
            reserved=["SO-2|LT-1|7", "SO-3|LT-1|7"],
        )
        check = reconcile(empty(), end)
        self.assertEqual(check["invalid_stock"], 1)
        self.assertEqual(check["extra_holds"], [("SO-3", "LT-1", 7)])

    def test_offsets_cannot_mask_missing_movements(self):
        end = empty()
        end.update(so=["SO-4|BR|SHIPPED|LT-1|4"], po=["PO-1|WH-HQ-001|RECEIVED|LT-1|4"])
        check = reconcile(empty(), end)
        self.assertFalse(check["stock_delta"])
        self.assertEqual(len(check["missing"]), 2)

    def test_boundary(self):
        self.assertEqual(
            distribution(range(1, 101), 95),
            dict(n=100, p95=95, p99=99, max=100, over=6),
        )
