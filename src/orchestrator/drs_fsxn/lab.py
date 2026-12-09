"""Lab-only tooling: create LUNs, igroup, maps and consistency group, and clean up before `terraform destroy`.

Kept out of the production Orchestrator; the handler gates it behind ENABLE_LAB_ACTIONS=true."""

from .logic import DRILL_PREFIX, LADDER_POLICY

# Deleted volumes the lab must not leave in the SVM recovery queue: drill clones and backup-restore-test scratch volumes.
LAB_QUEUE_GLOBS = (DRILL_PREFIX + "*", "drsfsxn_rt_*")


class LabTools:
    def __init__(self, cfg, ontap):
        self.cfg, self.ontap = cfg, ontap

    def lab_setup(self, iqn, igroup, luns, consistency_group=None):
        svm = self.cfg.svm
        if not self.ontap.igroup(svm, igroup):
            self.ontap.create_igroup(svm, igroup, [iqn])
        for spec in luns:
            path = f"/vol/{spec['volume']}/{spec['name']}"
            if not self.ontap.luns(svm, name=path):
                self.ontap.create_lun(svm, path, int(spec["sizeGb"]) * 1024 ** 3)
            if not self.ontap.lun_maps(svm, **{"lun.name": path, "igroup.name": igroup}):
                self.ontap.map_lun(svm, path, igroup, spec.get("lunId"))
        vols = sorted({s["volume"] for s in luns})
        if consistency_group and len(vols) > 1 and not self.ontap.cg(svm, consistency_group):
            self.ontap.create_cg(svm, consistency_group, vols)
        return {"igroup": igroup, "luns": [f"/vol/{s['volume']}/{s['name']}" for s in luns]}

    def lab_release_ladder(self):
        """Lab only (#180): stop the locked snapshot ladder so lab-down can wait out the locks that exist.

        The ladder policy keeps creating locked snapshots, and a locked snapshot blocks deleting its volume and the
        file system. Detaching the policy (to "none") from every volume and consistency group that carries it stops
        new locks; existing snapshots and their locks are untouched (they expire within lock_max_hours).
        """
        svm, released = self.cfg.svm, []
        for cg in self.ontap.list_cgs(svm):
            if ((cg.get("snapshot_policy") or {}).get("name")) == LADDER_POLICY:
                self.ontap.set_cg_snapshot_policy(cg["uuid"], "none")
                released.append(f"cg:{cg['name']}")
        for vol in self.ontap.volumes(svm, "*", fields="uuid,name,snapshot_policy"):
            if ((vol.get("snapshot_policy") or {}).get("name")) == LADDER_POLICY:
                self.ontap.set_volume_snapshot_policy(vol["uuid"], "none", enable_locking=False)
                released.append(f"volume:{vol['name']}")
        return {"released": released}

    def lab_cleanup(self, consistency_group):
        """Lab only, before `terraform destroy`: a consistency group blocks FSx volume deletion, and so does a
        deleted clone still in the SVM recovery queue (12 h on FSxN, #210), which counts as a clone of its parent."""
        svm = self.cfg.svm
        cg = self.ontap.cg(svm, consistency_group)
        if cg:
            self.ontap.delete_cg(cg["uuid"])
        purged = [glob for glob in LAB_QUEUE_GLOBS if self.ontap.purge_recovery_queue(svm, glob)]
        return {"deletedConsistencyGroup": bool(cg), "purgedRecoveryQueue": purged}
