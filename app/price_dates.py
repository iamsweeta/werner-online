"""Dates describe when evidence was obtained, never certify current tariffs."""
from datetime import datetime,timezone

class PriceDates:
    def __init__(self):
        self.oldest=None;self.newest=None;self.older_30_days=0;self.unknown=0

    def add(self,value):
        try:
            stamp=datetime.fromisoformat(str(value).replace('Z','+00:00'))
            if stamp.tzinfo is None:stamp=stamp.replace(tzinfo=timezone.utc)
            stamp=stamp.astimezone(timezone.utc)
        except (ValueError,TypeError):self.unknown+=1;return
        self.oldest=min(self.oldest,stamp) if self.oldest else stamp
        self.newest=max(self.newest,stamp) if self.newest else stamp
        if (datetime.now(timezone.utc)-stamp).total_seconds()>30*86400:self.older_30_days+=1

    def summary(self):
        return {'oldest':self.oldest.isoformat() if self.oldest else None,
                'newest':self.newest.isoformat() if self.newest else None,
                'older_30_days':self.older_30_days,'unknown':self.unknown}
