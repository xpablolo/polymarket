from pm_sports.research.esports.providers.oddspapi_provider import OddsPapiProvider
from pm_sports.research.esports.providers.opticodds_provider import OpticOddsProvider
from pm_sports.research.esports.providers.pandascore_provider import PandaScoreProvider
from pm_sports.research.esports.providers.abios_provider import AbiosProvider
PROVIDER_CLASSES = {"oddspapi": OddsPapiProvider, "opticodds": OpticOddsProvider, "pandascore": PandaScoreProvider, "abios": AbiosProvider}
__all__ = ["PROVIDER_CLASSES", "OddsPapiProvider", "OpticOddsProvider", "PandaScoreProvider", "AbiosProvider"]
