from greet import greet, add


def test_greet():
    assert greet("World") == "Hello, World!"


def test_add_positive_numbers():
    assert add(2, 3) == 5


def test_add_negative_numbers():
    assert add(-2, -3) == -5
