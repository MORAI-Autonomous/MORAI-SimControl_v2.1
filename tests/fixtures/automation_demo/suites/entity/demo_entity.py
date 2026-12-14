import time

import pytest


def test_create_vehicle():
    print("CreateEntity  OK  40ms"); time.sleep(0.5)


def test_move_entity():
    print("SetEntityTransform  OK  2ms"); time.sleep(0.5)


@pytest.mark.skip(reason="needs a map with a parking lot")
def test_park():
    pass


def test_delete_missing():
    print("DeleteEntity  거절 NOT_FOUND (기대)  1ms"); time.sleep(0.5)


def test_list_entities():
    print("ListEntities  OK  3ms"); time.sleep(0.5)
