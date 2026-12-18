import unittest

from inference_autoscaling_bench.policies import Bounds


class BoundsTests(unittest.TestCase):
    def test_a_minimum_below_one_or_above_the_maximum_is_refused(self):
        for low, high in ((0, 32), (-1, 4), (5, 3)):
            with self.subTest(low=low, high=high), self.assertRaises(ValueError):
                Bounds(low, high)

    def test_equal_bounds_are_a_fixed_pool(self):
        self.assertEqual(Bounds(4, 4).max_replicas, 4)


if __name__ == "__main__":
    unittest.main()
