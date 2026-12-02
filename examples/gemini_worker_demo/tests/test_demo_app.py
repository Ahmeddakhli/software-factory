from examples.gemini_worker_demo.src.demo_app import greet


def test_greet_returns_personalized_greeting():
    assert greet("Ahmed") == "Hello, Ahmed!"
