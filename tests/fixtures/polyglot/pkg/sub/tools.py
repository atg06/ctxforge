from .. import models
from ..models import helper, Base
from . import extra
from .extra import thing
from pkg.models import decorated
import pkg.sub.extra as ex
import requests


def use():
    return helper(1) + thing()
