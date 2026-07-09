"""The "collect the five" Platonic-solids motif — see design/platonic-solids.md.

Earned state is derived from existing data (no badge table to drift), the same
way profile history stats are computed.
"""
from .models import Bid, BidStatus, Solid, SolidStatus

# Ordered by face count = a deepening lean into the ask-for-help ethos.
SOLID_COLLECTION = [
    {"key": "tetrahedron", "name": "Tetrahedron", "faces": 4, "label": "Joined"},
    {"key": "cube", "name": "Cube", "faces": 6, "label": "Offered to help"},
    {"key": "octahedron", "name": "Octahedron", "faces": 8, "label": "Asked for help"},
    {"key": "dodecahedron", "name": "Dodecahedron", "faces": 12, "label": "Helped someone"},
    {"key": "icosahedron", "name": "Icosahedron", "faces": 20, "label": "Was helped"},
]


def earned_solids(user):
    """Return the five solids, each tagged with whether `user` has earned it yet."""
    earned = {
        "tetrahedron": True,  # always lit once the account exists
        "cube": Bid.objects.filter(bidder=user).exists(),
        "octahedron": Solid.objects.filter(asker=user).exists(),
        "dodecahedron": Bid.objects.filter(
            bidder=user, status=BidStatus.FULFILLED
        ).exists(),
        "icosahedron": Solid.objects.filter(
            asker=user, status=SolidStatus.RESOLVED
        ).exists(),
    }
    return [{**solid, "earned": earned[solid["key"]]} for solid in SOLID_COLLECTION]
