from pm_sports.research.esports.providers._fixture_provider import FixtureBackedEsportsProvider
class AbiosProvider(FixtureBackedEsportsProvider):
    name = "abios"; env_key_default = "ABIOS_API_KEY"; fixture_path = "data/examples/esports/abios_esports_odds_mock.json"; odds_capable = True
