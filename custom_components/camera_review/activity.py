"""Keep the last four distinct active cameras in stable tile positions."""


class ActivityTiles:
    def __init__(self):
        self.tiles = [None] * 4
        self.times = {}

    def record(self, camera, timestamp):
        if timestamp <= self.times.get(camera, 0):
            return False
        self.times[camera] = timestamp
        if camera in self.tiles:
            return True
        if None in self.tiles:
            slot = self.tiles.index(None)
        else:
            slot = min(range(4), key=lambda i: self.times[self.tiles[i]])
            if self.times[self.tiles[slot]] >= timestamp:
                return False
        self.tiles[slot] = camera
        return True
