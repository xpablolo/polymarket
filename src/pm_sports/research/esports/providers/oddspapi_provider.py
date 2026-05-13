from pm_sports.research.esports.providers._fixture_provider import FixtureBackedEsportsProvider
class OddsPapiProvider(FixtureBackedEsportsProvider):
    name = "oddspapi"; env_key_default = "ODDS_PAPI_KEY"; fixture_path = "data/examples/esports/oddspapi_esports_odds_mock.json"; odds_capable = True
