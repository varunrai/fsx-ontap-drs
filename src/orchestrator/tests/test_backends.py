"""#125: the backend registry (one orchestrator, several FSx for ONTAP file systems)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from drs_fsxn.backends import DEFAULT, Backend, load_registry, parse_registry  # noqa: E402

ENV = {"ONTAP_HOST": "198.51.100.5", "ONTAP_SECRET_ARN": "arn:secret:a", "SVM_NAME": "svm1",
       "PARAM_PREFIX": "/drs-fsxn/"}


class Params:
    """get_json_param only; counts calls."""

    def __init__(self, values=None):
        self.values, self.calls = values or {}, []

    def get_json_param(self, name):
        self.calls.append(name)
        return self.values.get(name)


def entry(host="198.51.100.5", svm="svm1", **extra):
    return {"ontapHost": host, "secretArn": f"arn:secret:{host}", "svm": svm, **extra}


class RegistryTests(unittest.TestCase):
    def test_env_default(self):
        aws = Params()
        reg = load_registry(ENV, aws)
        self.assertEqual(reg, {DEFAULT: Backend("default", "198.51.100.5", "arn:secret:a", "svm1", "", "/drs-fsxn")})
        self.assertEqual(aws.calls, [])

    def test_env_default_carries_the_file_system_id(self):
        reg = load_registry({**ENV, "FSX_FILE_SYSTEM_ID": "fs-0aaaaaaaaaaaaaaaa"}, Params())
        self.assertEqual(reg[DEFAULT].fsx_id, "fs-0aaaaaaaaaaaaaaaa")

    def test_param_registry(self):
        aws = Params({"/drs-fsxn/backends": {
            "a": entry(fsxId="fs-0aaaaaaaaaaaaaaaa"),
            "b": entry(host="198.51.100.6", paramPrefix="/drs-fsxn2/")}})
        reg = load_registry({**ENV, "BACKENDS_PARAM": "/drs-fsxn/backends"}, aws)
        self.assertEqual(sorted(reg), ["a", "b"])
        self.assertEqual(reg["a"], Backend("a", "198.51.100.5", "arn:secret:198.51.100.5", "svm1",
                                           "fs-0aaaaaaaaaaaaaaaa", "/drs-fsxn"))
        self.assertEqual(reg["b"].param_prefix, "/drs-fsxn2")
        self.assertEqual(aws.calls, ["/drs-fsxn/backends"])

    def test_refusals(self):
        bad = {
            "empty": {},
            "list": [entry()],
            "bad name": {"Bad": entry()},
            "name too long": {"a" * 33: entry()},
            "missing svm": {"a": {k: v for k, v in entry().items() if k != "svm"}},
            "empty secret": {"a": entry(secretArn="")},
            "unknown key": {"a": entry(x=1)},
            "prefix not a path": {"a": entry(paramPrefix="no-slash")},
            "not an object": {"a": "198.51.100.5"},
            "same ONTAP and SVM": {"a": entry(), "b": entry()},
        }
        for why, data in bad.items():
            with self.subTest(why), self.assertRaises(ValueError):
                parse_registry(data, "/drs-fsxn")

    def test_same_ontap_other_svm_is_fine(self):
        reg = parse_registry({"a": entry(), "b": entry(svm="svm2")}, "/drs-fsxn")
        self.assertEqual(sorted(reg), ["a", "b"])

    def test_missing_param_fails(self):
        with self.assertRaisesRegex(ValueError, "/drs-fsxn/backends"):
            load_registry({**ENV, "BACKENDS_PARAM": "/drs-fsxn/backends"}, Params())

    def test_env_default_needs_the_ontap_settings(self):
        with self.assertRaises(ValueError):
            load_registry({"SVM_NAME": "svm1"}, Params())


if __name__ == "__main__":
    unittest.main()
