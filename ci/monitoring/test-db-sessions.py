import runpy
import unittest

db = runpy.run_path("monitoring/collectors/db-sessions.py")


class Sessions(unittest.TestCase):
    def test_conn(self):
        cfg = dict(SPRING_DATASOURCE_URL="jdbc:postgresql://db.test.ap-northeast-2.rds.amazonaws.com:5432/noti_db?ssl=true",
                   SPRING_DATASOURCE_USERNAME="app", SPRING_DATASOURCE_PASSWORD="password $()")
        self.assertEqual(db["conn"](cfg).splitlines()[1:], ["5432", "noti_db", "app", "password $()"])
        for url in ["jdbc:postgresql://external:5432/db", "jdbc:postgresql://db.ap-northeast-2.rds.amazonaws.com/db/extra"]:
            with self.assertRaises(ValueError):
                db["conn"](dict(cfg, SPRING_DATASOURCE_URL=url))

    def test_complete_numeric_rows(self):
        sample = ["1|2|0|3"] * 6
        self.assertEqual(len(list(db["metrics"](sample))), 24)
        for rows in [sample[:5], ["1|2|3|bad"] * 6]:
            with self.assertRaises(ValueError):
                list(db["metrics"](rows))


if __name__ == "__main__":
    unittest.main()
