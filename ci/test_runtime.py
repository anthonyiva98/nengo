"""Check a simulation before optional dependencies are installed.

The target runs this module directly with unittest. It can also be collected
by pytest without maintaining a second copy of the simulation.
"""

import unittest

import numpy as np

import nengo


class RuntimeTest(unittest.TestCase):
    def test_constant_signal(self):
        """Check elapsed simulation time and one unfiltered sample per step."""
        # Exercise 100 one-millisecond steps with a nonzero, exactly representable input.
        steps = 100
        dt = 0.001
        signal = [0.5]

        with nengo.Network(seed=1) as model:
            probe = nengo.Probe(nengo.Node(signal))
        with nengo.Simulator(model, dt=dt, progress_bar=False) as sim:
            sim.run_steps(steps)
            self.assertEqual(sim.n_steps, steps)
            self.assertAlmostEqual(sim.time, steps * dt)
            # A direct, unfiltered probe records the constant vector once per step.
            expected = np.tile(signal, (steps, 1))
            np.testing.assert_allclose(sim.data[probe], expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
