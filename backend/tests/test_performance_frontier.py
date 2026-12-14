import unittest

from app.services.performance_frontier import performance_frontier


class PerformanceFrontierTests(unittest.TestCase):
    def test_removes_costlier_sidegrades_and_equal_cost_slower_options(self):
        options = [(5000, 70), (4000, 68), (9000, 69), (4000, 67), (12000, 90)]
        self.assertEqual(
            performance_frontier(options, cost=lambda row: row[0], fps=lambda row: row[1]),
            [(4000, 68), (5000, 70), (12000, 90)],
        )

    def test_merged_platform_gpu_packages_exclude_more_expensive_sidegrade(self):
        from app.services.upgrade_platforms import rational_platform_options
        def option(key,price,fps):
            return dict(key=key,price=price,fps=fps,gain=fps-40,selection_allowed=True)
        result=rational_platform_options([
            option("platform",20000,80),option("platform-gpu",50000,80),
            option("fast",60000,130),option("overspend",100000,131),
        ],120)
        self.assertEqual(result[0]["key"],"fast")
        self.assertNotIn("platform-gpu",[row["key"] for row in result])
        self.assertNotIn("overspend", [row["key"] for row in result])

    def test_platform_upgrade_keeps_meaningful_gain_above_target(self):
        from app.services.upgrade_platforms import rational_platform_options

        candidates = [dict(key=key, price=price, fps=fps, gain=fps-70, selection_allowed=True)
                      for key, price, fps in [('base', 38000, 120), ('higher', 47000, 144)]]
        self.assertEqual([row['key'] for row in rational_platform_options(candidates, 120)], ['base', 'higher'])

    def test_source_priority_is_independent_of_input_order(self):
        from app.services.upgrade_platforms import rational_platform_options
        measured=dict(key="measured",price=50000,fps=125,gain=50,selection_allowed=True,
                      prediction={"result_type":"measured_system_fps",
                                  "technical_details":{"status":"measured_reference"}})
        estimated=dict(key="estimated",price=10000,fps=200,gain=125,selection_allowed=True,
                       prediction={"result_type":"estimated_system_fps",
                                   "technical_details":{"status":"legacy_profile_estimate"}})
        for options in ([estimated,measured],[measured,estimated]):
            self.assertEqual(rational_platform_options(options,120)[0]["key"],"measured")
