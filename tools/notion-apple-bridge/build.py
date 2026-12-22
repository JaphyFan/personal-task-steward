#!/usr/bin/env python3
"""Build the fixed EventKit app; no permission requests or reminder mutations."""
import os
from pathlib import Path
import plistlib
import subprocess

os.umask(0o077)
here=Path(__file__).resolve().parent
runtime=here.parents[1]/".local-runtime/notion-apple-bridge"
app=runtime/"NotionAppleBridge.app"
binary=app/"Contents/MacOS/NotionAppleBridge"
binary.parent.mkdir(parents=True,exist_ok=True)
runtime.chmod(0o700)
info={"CFBundleIdentifier":"local.personaltasksteward.notion-apple-bridge",
      "CFBundleName":"Notion Apple Bridge","CFBundleExecutable":"NotionAppleBridge",
      "CFBundlePackageType":"APPL","CFBundleVersion":"1",
      "NSRemindersFullAccessUsageDescription":"为明确选择的Notion桥接专用清单创建、更新和验证提醒事项。其他原有清单不修改。",
      "NSRemindersUsageDescription":"为明确选择的Notion桥接专用清单创建、更新和验证提醒事项。"}
(app/"Contents/Info.plist").write_bytes(plistlib.dumps(info))
subprocess.run(["/usr/bin/swiftc","-module-cache-path",str(runtime/"swift-cache"),
                str(here/"eventkit.swift"),"-o",str(binary)],check=True)
subprocess.run(["/usr/bin/codesign","--force","--sign","-","--identifier",
                "local.personaltasksteward.notion-apple-bridge",str(app)],check=True)
print(binary)
