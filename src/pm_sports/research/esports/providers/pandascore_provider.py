from pm_sports.research.esports.providers._fixture_provider import FixtureBackedEsportsProvider
class PandaScoreProvider(FixtureBackedEsportsProvider):
    name = "pandascore"; env_key_default = "PANDASCORE_TOKEN"; fixture_path = "data/examples/esports/pandascore_esports_events_mock.json"; odds_capable = False; metadata_only = True
