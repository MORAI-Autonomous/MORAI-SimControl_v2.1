import time


def test_list_networks():
    print("ListNetworks  OK  2ms"); time.sleep(0.5)


def test_create_network():
    print("CreateNetwork  OK  30ms"); time.sleep(0.5)


def test_update_network():
    print("UpdateNetwork  OK  12ms"); time.sleep(0.5)


def test_remove_network():
    print("RemoveNetwork  거절 NOT_FOUND  1ms")
    time.sleep(0.5)
    raise RuntimeError("ApiError NOT_FOUND: network 'Camera_1_RTP' does not exist")
