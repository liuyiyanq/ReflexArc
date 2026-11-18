from reflexarc.env.v1 import env_pb2, env_pb2_grpc


def test_observation_roundtrip() -> None:
    obs = env_pb2.Observation(
        url="http://shop/orders",
        features=env_pb2.PageFeatures(has_iframe=True, shadow_root_count=2),
        milestones=[env_pb2.MilestoneResult(id="open_order", reached=True)],
    )
    assert env_pb2.Observation.FromString(obs.SerializeToString()) == obs


def test_action_oneof() -> None:
    action = env_pb2.Action(click=env_pb2.Click(x=10, y=20))
    assert action.WhichOneof("kind") == "click"


def test_stub_has_all_rpcs() -> None:
    rpcs = {"Reset", "Observe", "Step", "Verify", "Heartbeat", "Release"}
    assert rpcs <= set(dir(env_pb2_grpc.EnvServiceServicer))
