"""Small standalone check, also collectable by pytest."""

import unittest

import nengo
import numpy as np


class RuntimeTest(unittest.TestCase):
    def test_constant_signal(self):
        with nengo.Network(seed=1) as model:
            probe = nengo.Probe(nengo.Node([0.5]))
        with nengo.Simulator(model, dt=0.001, progress_bar=False) as sim:
            sim.run_steps(100)
            self.assertEqual(sim.n_steps, 100)
            self.assertAlmostEqual(sim.time, 0.1)
            np.testing.assert_allclose(sim.data[probe], np.full((100, 1), 0.5))


if __name__ == "__main__":
    unittest.main(verbosity=2)
