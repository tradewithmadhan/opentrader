#!/usr/bin/env python3
"""Run every test in this plugin: python tests/run_all.py"""
import sys
import unittest

loader = unittest.TestLoader()
suite = loader.discover(str(__import__("pathlib").Path(__file__).resolve().parent), pattern="test_*.py")
sys.exit(0 if unittest.TextTestRunner(verbosity=1).run(suite).wasSuccessful() else 1)
