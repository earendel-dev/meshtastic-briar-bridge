"""Age calculations shared by contact review and the protected profile owner."""
from math import isfinite
from time import time


def age_cutoff(days):
    """Use the contact's original added date and an exact number of elapsed days."""
    if type(days) is not int or not 1 <= days <= 30:
        raise ValueError('Invalid contact age')
    return time() - days * 86400


def older_contact(timestamp, cutoff):
    """Skip unknown or invalid historical dates and leave exact-boundary entries alone."""
    return (type(timestamp) in (int, float) and type(cutoff) in (int, float)
            and 0 < timestamp < cutoff and isfinite(cutoff))
