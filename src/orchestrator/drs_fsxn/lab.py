"""Lab-only tooling: create LUNs, igroup, maps and consistency group, and clean up before `terraform destroy`.

Kept out of the production Orchestrator; the handler gates it behind ENABLE_LAB_ACTIONS=true."""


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

    def lab_cleanup(self, consistency_group):
        """Lab only, before `terraform destroy`: a consistency group blocks FSx volume deletion."""
        cg = self.ontap.cg(self.cfg.svm, consistency_group)
        if cg:
            self.ontap.delete_cg(cg["uuid"])
        return {"deletedConsistencyGroup": bool(cg)}
