"""PR232 retrofit identity is isolated from ordinary GM configurations."""
import unittest
from opendbc.car import gen_empty_fingerprint
from opendbc.car.gm.interface import CarInterface
from opendbc.car.gm.values import CAR, is_ordinary_sdgm_profile
from opendbc.car.gm.fingerprints import FINGERPRINTS
from opendbc.car.gm.aol import qualified_gm


def envision_params(alpha=False, sascm=True, sascm_bus2=False):
  fingerprint = gen_empty_fingerprint()
  fingerprint[0] = dict(FINGERPRINTS[CAR.BUICK_ENVISION_SDGM][0])
  if sascm:
    fingerprint[0][0x2FF] = 8  # S-ASCM adapter announces itself
  if sascm_bus2:
    fingerprint.setdefault(2, {})[0x2FF] = 4
  return CarInterface.get_params(CAR.BUICK_ENVISION_SDGM, fingerprint, [], alpha, False, False)


class TestEnvisionSdgm(unittest.TestCase):
  def test_exact_stock_profile(self):
    for alpha in (False, True):
      cp = envision_params(alpha)
      self.assertTrue(cp.alphaLongitudinalAvailable)
      self.assertEqual(cp.openpilotLongitudinalControl, alpha)
      self.assertEqual(cp.pcmCruise, not alpha)
      self.assertEqual(cp.safetyConfigs[0].safetyParam, 0x1003 if alpha else 0xE900)
      self.assertTrue(is_ordinary_sdgm_profile(cp, longitudinal=alpha))
      self.assertTrue(qualified_gm(cp))
      CarInterface(cp)

  def test_without_adapter_longitudinal_stays_shut(self):
    cp = envision_params(alpha=True, sascm=False)
    self.assertFalse(cp.alphaLongitudinalAvailable)
    self.assertFalse(cp.openpilotLongitudinalControl)
    self.assertEqual(cp.safetyConfigs[0].safetyParam, 0xE900)
    self.assertTrue(is_ordinary_sdgm_profile(cp, longitudinal=False))

  def test_bus2_only_adapter_also_enables(self):
    cp = envision_params(alpha=True, sascm=False, sascm_bus2=True)
    self.assertTrue(cp.alphaLongitudinalAvailable)
    self.assertTrue(cp.openpilotLongitudinalControl)
    self.assertEqual(cp.safetyConfigs[0].safetyParam, 0x1003)
    self.assertTrue(is_ordinary_sdgm_profile(cp, longitudinal=True))

  def test_owner_cannot_be_borrowed(self):
    for identity in CAR:
      if identity == CAR.BUICK_ENVISION_SDGM:
        continue
      cp = envision_params()
      cp.carFingerprint = identity
      self.assertFalse(qualified_gm(cp), str(identity))
    # 0x1001 is Envision's own word after the 0xE900 -> 0x1001 translation, and 0x1401
    # only adds the optional BRAKE_C9 bit, so neither may be listed here.
    for word in (0x1003, 0x1403, 0xE901, 0x3001):
      cp = envision_params()
      cp.safetyConfigs[0].safetyParam = word
      self.assertFalse(qualified_gm(cp), hex(word))

  def test_analog_source_and_custom_frame_length(self):
    from opendbc.car.gm.carstate import CarState
    from opendbc.car import Bus
    from opendbc.can import CANPacker
    from opendbc.car.gm.values import DBC
    cp = envision_params()
    state = CarState(cp)
    parser = state.get_can_parsers(cp)[Bus.pt]
    self.assertIn('ECMAcceleratorPos', parser.vl)
    packer = CANPacker(DBC[cp.carFingerprint][Bus.pt])
    self.assertEqual(len(packer.make_can_msg('ECMAcceleratorPos', 0, {'BrakePedalPos': 10})[1]), 3)
