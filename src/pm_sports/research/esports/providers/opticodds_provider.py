from pm_sports.research.esports.providers._fixture_provider import FixtureBackedEsportsProvider
class OpticOddsProvider(FixtureBackedEsportsProvider):
    name = "opticodds"; env_key_default = "OPTICODDS_API_KEY"; fixture_path = "data/examples/esports/opticodds_esports_odds_mock.json"; odds_capable = True
