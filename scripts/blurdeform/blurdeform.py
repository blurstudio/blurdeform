from __future__ import annotations

import codecs
import os
from functools import partial
from typing import TYPE_CHECKING, Any
from xml.dom import minidom
from xml.etree import ElementTree

from maya import OpenMaya, cmds, mel
from Qt import QtCompat, QtCore, QtGui, QtWidgets

from . import blurAddPose, blurDeformQueryMeshes, extraWidgets, storeXml, utils

try:
    # Blur adds some extra signal handling to the top-level dialogs
    from blurdev.gui import Dialog
except ImportError:
    Dialog = QtWidgets.QDialog


if TYPE_CHECKING:
    Dialog = QtWidgets.QDialog


STRETCH = QtWidgets.QHeaderView.ResizeMode.Stretch
FIXED = QtWidgets.QHeaderView.ResizeMode.Fixed


def orderMelList(listInd):
    """Group contiguous index values as ranges

    An input like:
        [49, 60, 61, 62, 80, 81, 82, 83]
    results in:
        ['49', '60:62', '80:83']
    """
    ranges = {}
    # When listInd is sorted, the difference between idx and val is
    # the same for each contiguous chunk
    for idx, val in enumerate(sorted(listInd)):
        ranges.setdefault(val - idx, []).append(val)

    out = []
    # Because listInd was sorted, the .values() will automatically
    # be in order, so we don't have to sort again
    for rn in ranges.values():
        start, end = rn[0], rn[-1]
        if start == end:
            out.append(str(start))
        else:
            out.append(f"{start}:{end}")
    return out


def getVertsSelection():
    richSelList = OpenMaya.MSelectionList()
    OpenMaya.MGlobal.getActiveSelectionList(richSelList)

    toReturn = {}
    if richSelList.isEmpty():
        return toReturn

    iterSel = OpenMaya.MItSelectionList(richSelList)

    while not iterSel.isDone():
        component = OpenMaya.MObject()
        dagPath = OpenMaya.MDagPath()
        try:
            iterSel.getDagPath(dagPath, component)
        except Exception:
            iterSel.next()
            continue
        transform = dagPath.transform()
        depNode = OpenMaya.MFnDependencyNode(transform)
        depNode_name = cmds.ls(depNode.uniqueName())[0]

        if component.isNull():
            iterSel.next()
            continue

        elementIndices = []
        componentFn = OpenMaya.MFnComponent(component)
        count = componentFn.elementCount()
        if componentFn.componentType() == OpenMaya.MFn.kMeshPolygonComponent:
            polyIter = OpenMaya.MItMeshPolygon(dagPath, component)
            setOfVerts = set()
            connectedVertices = OpenMaya.MIntArray()
            while not polyIter.isDone():
                polyIter.getVertices(connectedVertices)
                setOfVerts.update(list(connectedVertices))
                polyIter.next()
            elementIndices.extend(list(setOfVerts))

        elif componentFn.componentType() == OpenMaya.MFn.kMeshEdgeComponent:
            edgeIter = OpenMaya.MItMeshEdge(dagPath, component)
            setOfVerts = set()
            while not edgeIter.isDone():
                setOfVerts.add(edgeIter.index(0))
                setOfVerts.add(edgeIter.index(1))
                edgeIter.next()
            elementIndices.extend(list(setOfVerts))

        elif componentFn.componentType() == OpenMaya.MFn.kMeshVertComponent:
            singleFn = OpenMaya.MFnSingleIndexedComponent(component)
            for i in range(count):
                elementIndices.append(singleFn.element(i))

        toReturn[depNode_name] = sorted(elementIndices)
        iterSel.next()
    return toReturn


class BlurDeformDialog(Dialog):
    if TYPE_CHECKING:
        label: QtWidgets.QLabel
        progressBar: QtWidgets.QProgressBar
        uiAddBlurNodeBTN: QtWidgets.QPushButton
        uiAddFrameBTN: QtWidgets.QPushButton
        uiAddMeshToBlurNodeBTN: QtWidgets.QPushButton
        uiAddPoseBTN: QtWidgets.QPushButton
        uiBlurNodesTW: QtWidgets.QTreeWidget
        uiDeleteBlurNodeBTN: QtWidgets.QPushButton
        uiDeleteFrameBTN: QtWidgets.QPushButton
        uiDeletePoseBTN: QtWidgets.QPushButton
        uiDisconnectMatrixBTN: QtWidgets.QPushButton
        uiEditModeBTN: QtWidgets.QPushButton
        uiEmptyFrameBTN: QtWidgets.QPushButton
        uiExitEditModeBTN: QtWidgets.QPushButton
        uiFramesTW: QtWidgets.QTreeWidget
        uiFromSelectionBTN: QtWidgets.QPushButton
        uiLocalDeformationRB: QtWidgets.QRadioButton
        uiMatLBL: QtWidgets.QLabel
        uiOptionsBTN: QtWidgets.QPushButton
        uiPickTransformBTN: QtWidgets.QPushButton
        uiPoseGB: QtWidgets.QGroupBox
        uiPosesTW: QtWidgets.QTreeWidget
        uiRefreshBTN: QtWidgets.QPushButton
        uiRmvMeshToBlurNodeBTN: QtWidgets.QPushButton
        uiTangentDeformationRB: QtWidgets.QRadioButton
        uiTransformLE: QtWidgets.QLineEdit

    def deltasCopy(self):
        selectedFrames = self.uiFramesTW.selectedItems()
        if not selectedFrames:
            return
        frameItem = selectedFrames[0]
        frameName = str(frameItem.data(0, QtCore.Qt.ItemDataRole.UserRole))
        self.copiedFrame = frameName

    def deltasPaste(self):
        selectedFrames = self.uiFramesTW.selectedItems()
        if not selectedFrames:
            return

        isMultiGeos = len(self.currentGeometries) > 1
        indicesToCopy = []
        if isMultiGeos:
            self.blurDeformQueryMeshesWin = utils.launchDialog(
                self,
                blurDeformQueryMeshes.BlurDeformQueryMeshes,
                self.blurDeformQueryMeshesWin,
                modal=True,
                instanced=True,
                lstMeshes=self.currentGeometries,
                listToSelect=self.currentGeometries,
                addComboMeshes=None,
            )

            selectedMeshes = self.blurDeformQueryMeshesWin.listSelectedMeshes
            indicesMeshes = list(
                zip(self.currentGeometriesIndices, self.currentGeometries)
            )
            for index, geo in indicesMeshes:
                if geo in selectedMeshes:
                    indicesToCopy.append(index)
        else:
            indicesToCopy = self.currentGeometriesIndices

        if not indicesToCopy:
            return

        # First COPY ------------------------
        dicOfCOPYvalues = {}
        copiedFrameIndices = (
            cmds.getAttr(self.copiedFrame + ".storedVectors", multiIndices=True) or []
        )
        for indexGeo in copiedFrameIndices:
            indicesVectorMvt = cmds.getAttr(
                self.copiedFrame + f".storedVectors[{indexGeo}].multiVectorMovements",
                multiIndices=True,
            )
            if indicesVectorMvt:
                vectorMvts = []
                for indexVtx in indicesVectorMvt:
                    (val,) = cmds.getAttr(
                        self.copiedFrame
                        + f".storedVectors[{indexGeo}].multiVectorMovements[{indexVtx}]"
                    )
                    vectorMvts.append((indexVtx, val))
                dicOfCOPYvalues[indexGeo] = vectorMvts

        # Now PASTE ----------------------
        # first we clear all mvts
        for frameItem in selectedFrames:
            frameName = str(frameItem.data(0, QtCore.Qt.ItemDataRole.UserRole))
            storedVectorsIndices = (
                cmds.getAttr(frameName + ".storedVectors", multiIndices=True) or []
            )
            for indexGeo in indicesToCopy:  # remove if it's in the copy list
                if indexGeo in storedVectorsIndices:
                    cmds.removeMultiInstance(
                        frameName + f".storedVectors[{indexGeo}]",
                        b=True,
                    )

            # then set them
            for indexGeo in indicesToCopy:  # remove if it's in the copy list
                if indexGeo in dicOfCOPYvalues:
                    vectorMvts = dicOfCOPYvalues[indexGeo]
                    for indexVtx, val in vectorMvts:
                        cmds.setAttr(
                            frameName
                            + ".storedVectors[{indexGeo}].multiVectorMovements[{indexVtx}]",
                            *val,
                        )

    def bake(self, typeOfBake=""):
        # self.applyScriptJob=False
        tim = cmds.currentTime(query=True)
        with extraWidgets.WaitCursorCtxt(suspendRefresh=True):
            selectedFrames = self.uiFramesTW.selectedItems()

            for frameItem in selectedFrames:
                frameName = str(frameItem.data(0, QtCore.Qt.ItemDataRole.UserRole))
                geoIndices = (
                    cmds.getAttr(frameName + ".storedVectors", multiIndices=True) or []
                )
                dicVal = {"frameName": frameName, "typeOfBake": typeOfBake}
                attributeForBaking = "{frameName}.{typeOfBake}".format(**dicVal)
                for geoIndex in geoIndices:
                    dicVal["geoIndex"] = geoIndex

                    # getAttr at time doesn't always work because maya is horrible
                    frame = cmds.getAttr("{frameName}.frame".format(**dicVal))
                    cmds.currentTime(frame)
                    percent = cmds.getAttr(attributeForBaking)
                    if typeOfBake == "offset":
                        percent += 1.0

                    vectorMovementsIndices = (
                        cmds.getAttr(
                            "{frameName}.storedVectors[{geoIndex}].multiVectorMovements".format(
                                **dicVal
                            ),
                            multiIndices=True,
                        )
                        or []
                    )
                    for vertexInd in vectorMovementsIndices:
                        dicVal["vertexIndex"] = vertexInd
                        vtxStorage = "{frameName}.storedVectors[{geoIndex}].multiVectorMovements[{vertexIndex}]".format(
                            **dicVal
                        )
                        (val,) = cmds.getAttr(vtxStorage)
                        newValue = [vec * percent for vec in val]
                        cmds.setAttr(vtxStorage, *newValue)
                # here
                inConn = cmds.listConnections(
                    attributeForBaking, source=True, destination=False, plugs=True
                )
                if inConn:
                    cmds.disconnectAttr(inConn[0], attributeForBaking)
                valReset = 0.0 if typeOfBake == "offset" else 1.0
                cmds.setAttr(attributeForBaking, valReset)
        cmds.currentTime(tim)

    def setSelectedVerticestoInBetweenFrame(self):
        selectedVertices = getVertsSelection()
        if not selectedVertices:
            return
        selectedFrames = self.uiFramesTW.selectedItems()
        if not selectedFrames:
            return

        # work only for 1 frame at a time right now
        frameItem = selectedFrames[0]
        frameName = str(frameItem.data(0, QtCore.Qt.ItemDataRole.UserRole))

        frameIndex = cmds.getAttr(frameName + ".frame")
        cmds.currentTime(frameIndex)

        # 0 storeBasicMvt
        currentPosi = {}
        for geo, vertices in selectedVertices.items():
            toGetPosi = [f"{geo}.vtx[{el}]" for el in orderMelList(vertices)]
            xDest = cmds.xform(toGetPosi, query=True, worldSpace=True, translation=True)
            currentPosi[geo] = xDest

        # 1 - disable frame
        cmds.setAttr(frameName + ".frameEnabled", 0)

        # 2 - store position
        theDeltas = {}
        for geo, vertices in selectedVertices.items():
            toGetPosi = [f"{geo}.vtx[{el}]" for el in orderMelList(vertices)]
            xDest = cmds.xform(toGetPosi, query=True, worldSpace=True, translation=True)
            deltas = [a_i - b_i for a_i, b_i in zip(xDest, currentPosi[geo])]
            theDeltas[geo] = list(zip(deltas[0::3], deltas[1::3], deltas[2::3]))

        # 3 - enable frame
        cmds.setAttr(frameName + ".frameEnabled", 1)

        # 4 - now apply
        storedVectorsIndices = (
            cmds.getAttr(frameName + ".storedVectors", multiIndices=True) or []
        )

        for geo, thevertIndices in selectedVertices.items():
            if geo in self.currentGeometries:
                indexGeo = self.currentGeometriesIndices[
                    self.currentGeometries.index(geo)
                ]
                if indexGeo in storedVectorsIndices:
                    mvtIndices = (
                        cmds.getAttr(
                            frameName
                            + f".storedVectors[{indexGeo}].multiVectorMovements",
                            multiIndices=True,
                        )
                        or []
                    )
                else:
                    mvtIndices = []
                for i, indexVtx in enumerate(thevertIndices):
                    deltaMvt = theDeltas[geo][i]
                    if indexVtx in mvtIndices:
                        (currentVal,) = cmds.getAttr(
                            frameName
                            + f".storedVectors[{indexGeo}].multiVectorMovements[{indexVtx}]"
                        )
                        addMVt = [deltaMvt[i] + currentVal[i] for i in range(3)]
                        cmds.setAttr(
                            frameName
                            + f".storedVectors[{indexGeo}].multiVectorMovements[{indexVtx}]",
                            *addMVt,
                        )
                    else:
                        cmds.setAttr(
                            frameName
                            + f".storedVectors[{indexGeo}].multiVectorMovements[{indexVtx}]",
                            *deltaMvt,
                        )

    def removeSelectedVerticesFromFrame(self):
        selectedVertices = getVertsSelection()
        if not selectedVertices:
            cmds.confirmDialog(
                title="remove verts", message="select some vertices\nFailed"
            )
            return
        # get an easy array to deal with
        indicesMeshes = sorted(
            zip(self.currentGeometriesIndices, self.currentGeometries)
        )
        lstMsh = [""] * (max(self.currentGeometriesIndices) + 1)
        for ind, msh in indicesMeshes:
            lstMsh[ind] = msh

        selectedFrames = self.uiFramesTW.selectedItems()
        if not selectedFrames:
            return

        for frameItem in selectedFrames:
            frameName = str(frameItem.data(0, QtCore.Qt.ItemDataRole.UserRole))

            storedVectorsIndices = (
                cmds.getAttr(frameName + ".storedVectors", multiIndices=True) or []
            )
            for indexGeo in storedVectorsIndices:
                geoName = lstMsh[indexGeo]
                if geoName not in selectedVertices:
                    continue
                verticesIndToDelete = selectedVertices[geoName]

                mvtIndices = cmds.getAttr(
                    frameName + f".storedVectors[{indexGeo}].multiVectorMovements",
                    multiIndices=True,
                )
                if mvtIndices:
                    mvtIndices = list(map(int, mvtIndices))
                    toDeleteSet = set(verticesIndToDelete).intersection(set(mvtIndices))
                    if len(toDeleteSet) == len(mvtIndices):  # delete All the array
                        cmds.removeMultiInstance(
                            frameName + f".storedVectors[{indexGeo}]",
                            b=True,
                        )
                    else:
                        for indVtx in toDeleteSet:
                            cmds.removeMultiInstance(
                                frameName
                                + f".storedVectors[{indexGeo}].multiVectorMovements[{indVtx}]",
                                b=True,
                            )

    def getListDeformationFrames(self):
        defIndices = cmds.getAttr(self.currentPose + ".deformations", multiIndices=True)
        if not defIndices:
            defIndices = []
        listDeformationsIndices = list(map(int, defIndices))
        listDeformationsFrame = [
            cmds.getAttr(self.currentPose + f".deformations[{ind}].frame")
            for ind in listDeformationsIndices
        ]

        return listDeformationsFrame

    # ---------------- All the Adds --------------------------------------------------------------
    def addDeformer(self):
        with extraWidgets.WaitCursorCtxt():
            newBlurSculpt = cmds.deformer(type="blurSculpt")

            (self.currentBlurNode,) = newBlurSculpt
            (
                self.currentGeometries,
                self.currentGeometriesIndices,
            ) = self.getGeom(self.currentBlurNode, transform=True)

            self.currentPose = ""
            self.refresh()

    def addMeshToDeformer(self):
        sel = cmds.ls(selection=True, transforms=True)
        cmds.deformer(self.currentBlurNode, edit=True, geometry=sel)
        self.refresh()

    def addNewPose(self, poseName, local=False, poseTransform="", withRefresh=True):
        dicCmd = {"poseName": poseName, "addPose": True}

        if local and poseTransform.strip() not in ["N/A", ""]:
            poseTransformExists = cmds.ls(poseTransform)
            if poseTransformExists:
                dicCmd["poseTransform"] = poseTransform

        cmds.blurSculpt(self.currentBlurNode, **dicCmd)

        poseList = cmds.getAttr(self.currentBlurNode + ".poses", multiIndices=True)
        self.currentPose = f"{self.currentBlurNode}.poses[{max(poseList)}]"

        deformationType = 0 if local else 1  # maya type
        cmds.setAttr(self.currentPose + ".deformationType", deformationType)

        if withRefresh:
            self.refreshListPoses(selectLast=True)

    def doDuplicate(self):
        if self.clickedItem is None:
            return
        frameIndex = float(self.clickedItem.text(0))
        result = cmds.promptDialog(
            title="Duplicate Frame",
            message="Enter new Frame:",
            button=["OK", "Cancel"],
            defaultButton="OK",
            cancelButton="Cancel",
            dismissString="Cancel",
        )

        if result == "OK":
            text = cmds.promptDialog(query=True, text=True)
            try:
                newTime = float(text)
            except ValueError:
                return
            self.duplicateFrame(frameIndex, newTime)

    def duplicateFrame(self, prevTime, currTime):
        with extraWidgets.WaitCursorCtxt():
            listDeformationsIndices = list(
                map(
                    int,
                    cmds.getAttr(self.currentPose + ".deformations", multiIndices=True),
                )
            )

            dicVal: dict[str, Any] = {"pose": self.currentPose}

            listDeformationsFrame = {}
            for ind in listDeformationsIndices:
                dicVal["ind"] = ind
                frame = cmds.getAttr(
                    "{pose}.deformations[{ind}].frame".format(**dicVal)
                )
                listDeformationsFrame[frame] = ind

            if prevTime not in listDeformationsFrame:
                return
            oldIndex = listDeformationsFrame[prevTime]

            dicVal["frame"] = max(listDeformationsIndices) + 1
            dicVal["prevFrame"] = oldIndex

            for att in ["gain", "offset", "frameEnabled"]:
                val = cmds.getAttr(
                    "{pose}.deformations[{prevFrame}].".format(**dicVal) + att
                )
                cmds.setAttr(
                    "{pose}.deformations[{frame}].".format(**dicVal) + att, val
                )
            cmds.setAttr(
                "{pose}.deformations[{frame}].frame".format(**dicVal), currTime
            )

            storedVectorsIndices = (
                cmds.getAttr(
                    "{pose}.deformations[{prevFrame}].storedVectors".format(**dicVal),
                    multiIndices=True,
                )
                or []
            )
            for indexGeo in storedVectorsIndices:
                dicVal["indexGeo"] = indexGeo
                indicesVectorMvt = cmds.getAttr(
                    "{pose}.deformations[{prevFrame}].storedVectors[{indexGeo}].multiVectorMovements".format(
                        **dicVal
                    ),
                    multiIndices=True,
                )
                if indicesVectorMvt:
                    for ind in indicesVectorMvt:
                        dicVal["vecInd"] = ind
                        (val,) = cmds.getAttr(
                            "{pose}.deformations[{prevFrame}].storedVectors[{indexGeo}].multiVectorMovements[{vecInd}]".format(
                                **dicVal
                            )
                        )
                        cmds.setAttr(
                            "{pose}.deformations[{frame}].storedVectors[{indexGeo}].multiVectorMovements[{vecInd}]".format(
                                **dicVal
                            ),
                            *val,
                        )

        QtCore.QTimer.singleShot(
            0, partial(self.refresh, selectTime=True, selTime=currTime)
        )

    def addNewFrame(self):
        if self.currentPose == "":
            return

        isMultiGeos = len(self.currentGeometries) > 1

        cmds.selectMode(object=True)
        selection = cmds.ls(selection=True, transforms=True)
        toHide = []
        objsToAdd = []
        if not selection:
            objsToAdd = self.resForDuplicate
        else:
            objsWithAttributes = [
                geo
                for geo in selection
                if cmds.attributeQuery("blurSculptIndex", node=geo, exists=True)
            ]
            if objsWithAttributes:
                listResForDuplicate = cmds.ls(self.resForDuplicate)
                listResForDuplicate.extend(
                    set(objsWithAttributes) - set(listResForDuplicate)
                )
                if len(listResForDuplicate) != len(objsWithAttributes):
                    self.blurDeformQueryMeshesWin = utils.launchDialog(
                        self,
                        blurDeformQueryMeshes.BlurDeformQueryMeshes,
                        self.blurDeformQueryMeshesWin,
                        modal=False,
                        instanced=False,
                        lstMeshes=listResForDuplicate,
                        listToSelect=objsWithAttributes,
                        addComboMeshes=None,
                    )
                    objsToAdd = self.blurDeformQueryMeshesWin.listSelectedMeshes
                else:
                    objsToAdd = objsWithAttributes

            elif isMultiGeos:  # we need the destMesh to be selected
                added = False
                if len(selection) == 2:
                    lastGeo = selection[1]
                    if lastGeo in self.currentGeometries:
                        self.doAddNewFrame(self.currentBlurNode, lastGeo, selection[0])
                        toHide.append(selection[0])
                        added = True
                if not added:  # popup window
                    self.blurDeformQueryMeshesWin = utils.launchDialog(
                        self,
                        blurDeformQueryMeshes.BlurDeformQueryMeshes,
                        self.blurDeformQueryMeshesWin,
                        modal=True,
                        instanced=True,
                        lstMeshes=selection,
                        listToSelect=selection,
                        addComboMeshes=self.currentGeometries,
                    )
                    selectedMeshes = self.blurDeformQueryMeshesWin.listSelectedMeshes
                    for geo, sourceMesh in selectedMeshes:
                        self.doAddNewFrame(self.currentBlurNode, sourceMesh, geo)
                        toHide.append(geo)
                    objsToAdd = []
            else:  # solo geo to Add, fairly StraighbtForward right ?
                if len(selection) == 2:
                    lastGeo = selection[1]
                    if lastGeo in self.currentGeometries:
                        self.doAddNewFrame(self.currentBlurNode, lastGeo, selection[0])
                        toHide.append(selection[0])
                else:
                    self.doAddNewFrame(
                        self.currentBlurNode,
                        self.currentGeometries[0],
                        selection[0],
                    )
                    toHide.append(selection[0])

        # in case of multiSelect or nothing Select
        for geo in objsToAdd:
            # get the attributes
            blurSculptNode = cmds.getAttr(geo + ".blurSculptNode")
            sourceMesh = cmds.getAttr(geo + ".sourceMesh")
            if cmds.objExists(sourceMesh) and cmds.objExists(blurSculptNode):
                self.doAddNewFrame(blurSculptNode, sourceMesh, geo)
                toHide.append(geo)

        if toHide:
            cmds.hide(toHide)
        self.exitEditMode()

        self.refresh(selectTime=True, selTime=cmds.currentTime(query=True))

    def doAddNewFrame(self, blurNode, currentGeom, targetMesh):
        print(blurNode, currentGeom, targetMesh)
        (prt,) = cmds.listRelatives(targetMesh, parent=True, path=True) or [None]
        [
            cmds.setAttr(targetMesh + "." + att + axis, lock=False)
            for att in "trs"
            for axis in " xyz"
        ]
        if prt != currentGeom:
            cmds.parent(targetMesh, currentGeom)
        cmds.makeIdentity(
            targetMesh,
            apply=True,
            translate=False,
            rotate=True,
            scale=False,
            normal=0,
            preserveNormals=True,
        )
        if prt is not None:
            cmds.parent(targetMesh, prt)
        else:
            cmds.parent(targetMesh, world=True)

        poseName = cmds.getAttr(self.currentPose + ".poseName")

        listDeformationsFrame = self.getListDeformationFrames()
        if not listDeformationsFrame:
            listDeformationsFrame = []

        cmds.blurSculpt(
            currentGeom,
            blurSculptName=self.currentBlurNode,
            addAtTime=targetMesh,
            poseName=poseName,
            offset=self.offset,
        )

    def clearVectorMvts(self, currTime):
        listDeformationsIndices = list(
            map(
                int, cmds.getAttr(self.currentPose + ".deformations", multiIndices=True)
            )
        )
        listDeformationsFrame = self.getListDeformationFrames()
        frameIndex = listDeformationsIndices[listDeformationsFrame.index(currTime)]

        dicVal = {
            "blurNode": self.currentBlurNode,
            "currentPose": self.currentPose,
        }
        dicVal["indDeform"] = frameIndex

        storedVectorsIndices = (
            cmds.getAttr(
                "{currentPose}.deformations[{indDeform}].storedVectors".format(
                    **dicVal
                ),
                multiIndices=True,
            )
            or []
        )
        for indexGeo in storedVectorsIndices:
            dicVal["indexGeo"] = indexGeo
            cmds.removeMultiInstance(
                "{currentPose}.deformations[{indDeform}].storedVectors[{indexGeo}]".format(
                    **dicVal
                ),
                b=True,
            )

    def addEmptyFrame(self):
        deformList = cmds.getAttr(self.currentPose + ".deformations", multiIndices=True)

        listDeformationsIndices = list(map(int, deformList)) if deformList else []
        currTime = cmds.currentTime(query=True)

        dicVal: dict[str, Any] = {"pose": self.currentPose}
        dicVal["frame"] = (
            max(listDeformationsIndices) + 1 if listDeformationsIndices else 0
        )
        listDeformationsFrame = self.getListDeformationFrames()

        if currTime in listDeformationsFrame:
            res = cmds.confirmDialog(
                title="clear frame",
                message=f"frame {currTime} exists, do you want to clear mvts?\nNo Undo",
                button=("Yes", "No"),
                defaultButton="Yes",
                cancelButton="No",
                dismissString="No",
            )
            if res == "Yes":
                self.clearVectorMvts(currTime)
        else:
            cmds.setAttr(
                "{pose}.deformations[{frame}].frame".format(**dicVal), currTime
            )
            cmds.setAttr("{pose}.deformations[{frame}].gain".format(**dicVal), 1.0)

        self.refresh(selectTime=True, selTime=currTime)

    def delete_frame(self):
        framesToDelete = sorted(
            [
                float(currentFrameItem.text(0))
                for currentFrameItem in self.uiFramesTW.selectedItems()
            ]
        )
        framesToDelete = list(map(str, framesToDelete))

        res = cmds.confirmDialog(
            title="delete",
            message=f"Do you want to delete the frames {framesToDelete}?\nNo Undo",
            button=("Yes", "No"),
            defaultButton="Yes",
            cancelButton="No",
            dismissString="No",
        )
        if res == "Yes":
            for currentFrameItem in self.uiFramesTW.selectedItems():
                toDelete = str(
                    currentFrameItem.data(0, QtCore.Qt.ItemDataRole.UserRole)
                )
                cmds.removeMultiInstance(toDelete, b=True)
            self.refresh()

    def delete_pose(self):
        if cmds.objExists(self.currentPose):
            poseName = cmds.getAttr(self.currentPose + ".poseName")
            res = cmds.confirmDialog(
                title="delete",
                message=f"Do you want to delete the pose [{poseName}]?\nNo Undo",
                button=("Yes", "No"),
                defaultButton="Yes",
                cancelButton="No",
                dismissString="No",
            )
            if res == "Yes":
                cmds.removeMultiInstance(self.currentPose, b=True)
                self.currentPose = ""
                self.refresh()

    def rmvMeshFromDeformer(self):
        blurNode = self.currentBlurNode
        for nd in cmds.ls(selection=True, transforms=True):
            cmds.deformer(blurNode, edit=True, remove=True, geometry=nd)
        self.refresh()
        if not cmds.deformer(blurNode, query=True, geometry=True):
            cmds.delete(blurNode)

    def delete_sculpt(self):
        res = cmds.confirmDialog(
            title="delete",
            message=f"Do you want to delete the blurNode [{self.currentBlurNode}]?\nNo Undo",
            button=("Yes", "No"),
            defaultButton="Yes",
            cancelButton="No",
            dismissString="No",
        )
        if res == "Yes":
            cmds.delete(self.currentBlurNode)
            self.currentBlurNode = ""
            self.currentGeom = ""
            self.currentPose = ""
            self.refresh()

    # ----------------- ARRAY CHANGE FUNCTIONS -------------------------------
    def isValidName(self, theName, oldName=""):
        listPoses = cmds.blurSculpt(self.currentBlurNode, query=True, listPoses=True)
        if not listPoses:
            listPoses = []
        if listPoses and oldName and (oldName in listPoses):
            listPoses.remove(oldName)
        return theName not in listPoses

    def renamePose(self, item, column):
        newName = item.text(0)
        blurPose = str(item.data(0, QtCore.Qt.ItemDataRole.UserRole))

        prevName = cmds.getAttr(blurPose + ".poseName")
        if newName != prevName:
            if self.isValidName(newName, oldName=prevName):
                cmds.setAttr(blurPose + ".poseName", newName, type="string")
            else:
                with extraWidgets.toggleBlockSignals([self.uiPosesTW]):
                    item.setText(0, str(prevName))

        # check state
        isChecked = item.checkState(column) == QtCore.Qt.CheckState.Checked
        prevVal = cmds.getAttr(blurPose + ".poseEnabled")
        if isChecked != prevVal:
            cmds.setAttr(blurPose + ".poseEnabled", isChecked)

    def refreshListFramesAndSelect(self, timeToSelect):
        listDeformationsFrame = sorted(self.getListDeformationFrames())

        listCurrentFrames = []
        for i in range(self.uiFramesTW.topLevelItemCount()):
            item = self.uiFramesTW.topLevelItem(i)
            val = 0.0
            if item is not None:
                val = float(item.text(0))
            listCurrentFrames.append(val)

        if listCurrentFrames != listDeformationsFrame:
            self.refreshListFrames()
            cmds.evalDeferred(partial(self.selectFrameTime, timeToSelect))

    def selectFrameTime(self, timeToSelect):
        selectionDone = False
        for i in range(self.uiFramesTW.topLevelItemCount()):
            itemFrame = self.uiFramesTW.topLevelItem(i)
            if itemFrame is not None:
                theTime = float(itemFrame.text(0))
                if theTime == timeToSelect:
                    self.uiFramesTW.setCurrentItem(itemFrame)
                    selectionDone = True
                    break
        if not selectionDone:
            self.uiFramesTW.selectionModel().clearSelection()

    def refreshPoseInfo(self, item, prevItem):
        blurPose = str(item.data(0, QtCore.Qt.ItemDataRole.UserRole))
        self.currentPose = blurPose
        self.refreshListFrames()

        deformationType = cmds.getAttr(blurPose + ".deformationType")
        if deformationType == 0:
            inConnections = cmds.listConnections(
                blurPose + ".poseMatrix", source=True, destination=False
            )
            if not inConnections:
                val = "N/A"
            else:
                val = inConnections[0]
            self.uiTransformLE.setText(val)
            self.uiLocalDeformationRB.setChecked(True)
        else:
            self.uiTangentDeformationRB.setChecked(True)
        self.uiTransformLE.setVisible(deformationType == 0)
        self.uiMatLBL.setVisible(deformationType == 0)
        self.uiPickTransformBTN.setVisible(deformationType == 0)
        self.uiDisconnectMatrixBTN.setVisible(deformationType == 0)

    def connectMatrix(self):
        selection = cmds.ls(selection=True, transforms=True)
        if selection:
            self.uiTransformLE.setText(selection[0])
            cmds.connectAttr(
                selection[0] + ".matrix",
                self.currentPose + ".poseMatrix",
                force=True,
            )

    def disConnectMatrix(self):
        inConnections = cmds.listConnections(
            self.currentPose + ".poseMatrix", source=True, destination=False, plugs=True
        )
        if inConnections:
            cmds.disconnectAttr(inConnections[0], self.currentPose + ".poseMatrix")
        self.uiTransformLE.setText("N/A")

    def isValidFrame(self, newFrame, oldFrame=-1):
        listDeformationsFrame = self.getListDeformationFrames()

        if not listDeformationsFrame:
            listDeformationsFrame = []
        if listDeformationsFrame and oldFrame and (oldFrame in listDeformationsFrame):
            listDeformationsFrame.remove(oldFrame)
        return newFrame not in listDeformationsFrame

    def changeTheFrame(self, item, column):
        newFrame = item.text(0)
        try:
            floatFrame = float(newFrame)
        except ValueError:
            cmds.confirmDialog(message="not a float", title="ERROR")
            return
        frameChannel = str(item.data(0, QtCore.Qt.ItemDataRole.UserRole))
        oldFrame = cmds.getAttr(frameChannel + ".frame")
        changeOccured = False
        if floatFrame != oldFrame:
            if self.isValidFrame(floatFrame, oldFrame=oldFrame):
                cmds.setAttr(frameChannel + ".frame", floatFrame)
                changeOccured = True
            else:
                with extraWidgets.toggleBlockSignals([self.uiFramesTW]):
                    item.setText(0, str(oldFrame))
        # check state
        isChecked = item.checkState(0) == QtCore.Qt.CheckState.Checked
        prevVal = cmds.getAttr(frameChannel + ".frameEnabled")
        if isChecked != prevVal:
            cmds.setAttr(frameChannel + ".frameEnabled", isChecked)

        if changeOccured:
            self.refreshListFramesAndSelect(floatFrame)

    def selectFrameInTimeLine(self):
        with extraWidgets.toggleBlockSignals([self.uiFramesTW]):
            first = True
            selectedItems = self.uiFramesTW.selectedItems()
            for item in selectedItems:
                indexFrame = self.uiFramesTW.indexOfTopLevelItem(item)
                self.blurTimeSlider.listKeys[indexFrame].select(
                    addSel=not first, selectInTree=False
                )
                first = False

    # ---------------------- display of ARRAY --------------------------------------
    def addKeyToTimePort(self, listDeformationsFrame):
        if self.addTimeLine:
            self.blurTimeSlider.deleteKeys()
            for keyTime, isEmpty in listDeformationsFrame:
                self.blurTimeSlider.addDisplayKey(keyTime, isEmpty=isEmpty)

    def refreshListFrames(self):
        with extraWidgets.toggleBlockSignals([self.uiFramesTW]):
            self.uiFramesTW.clear()
            self.uiFramesTW.setColumnCount(4)
            self.uiFramesTW.setHeaderLabels(["frame", "\u00d8", "gain", "offset"])

            listDeformationsFrame = self.getListDeformationFrames()
            listFramesViewPort = []
            if listDeformationsFrame:
                listDeformationsIndices = cmds.getAttr(
                    self.currentPose + ".deformations", multiIndices=True
                )
                if not listDeformationsIndices:
                    listDeformationsIndices = []

                listDeformationsFrameandIndices = [
                    (listDeformationsFrame[i], listDeformationsIndices[i])
                    for i in range(len(listDeformationsFrame))
                ]
                listDeformationsFrameandIndices.sort()
                for (
                    deformFrame,
                    logicalFrameIndex,
                ) in listDeformationsFrameandIndices:
                    frameItem = QtWidgets.QTreeWidgetItem()
                    frameItem.setText(0, str(deformFrame))
                    frameItem.setFlags(
                        frameItem.flags()
                        | QtCore.Qt.ItemFlag.ItemIsEditable
                        | QtCore.Qt.ItemFlag.ItemIsUserCheckable
                    )

                    checkState = cmds.getAttr(
                        self.currentPose
                        + f".deformations[{logicalFrameIndex}].frameEnabled"
                    )
                    if checkState:
                        frameItem.setCheckState(0, QtCore.Qt.CheckState.Checked)
                    else:
                        frameItem.setCheckState(0, QtCore.Qt.CheckState.Unchecked)

                    frameItem.setData(
                        0,
                        QtCore.Qt.ItemDataRole.UserRole,
                        self.currentPose + f".deformations[{logicalFrameIndex}]",
                    )
                    frameItem.setText(2, "0.")
                    frameItem.setText(3, "0.")

                    storedVectorsIndices = (
                        cmds.getAttr(
                            self.currentPose
                            + f".deformations[{logicalFrameIndex}].storedVectors",
                            multiIndices=True,
                        )
                        or []
                    )
                    vectorMovementsIndices = []
                    for ind in storedVectorsIndices:
                        vectorMovementsIndices = cmds.getAttr(
                            self.currentPose
                            + f".deformations[{logicalFrameIndex}].storedVectors[{ind}].multiVectorMovements",
                            multiIndices=True,
                        )
                        if vectorMovementsIndices:
                            break
                    if not vectorMovementsIndices:
                        frameItem.setBackground(0, QtGui.QBrush(self.blueCol))
                        frameItem.setText(1, "\u00d8")
                        listFramesViewPort.append((deformFrame, True))
                    else:
                        listFramesViewPort.append((deformFrame, False))

                    self.uiFramesTW.addTopLevelItem(frameItem)
                    newWidgetGain = extraWidgets.SpinnerWidget(
                        self.currentPose + f".deformations[{logicalFrameIndex}].gain",
                        singleStep=0.1,
                        precision=2,
                    )
                    newWidgetGain.setMinimumHeight(20)
                    newWidgetOffset = extraWidgets.SpinnerWidget(
                        self.currentPose + f".deformations[{logicalFrameIndex}].offset",
                        singleStep=0.1,
                        precision=2,
                    )
                    self.uiFramesTW.setItemWidget(frameItem, 2, newWidgetGain)
                    self.uiFramesTW.setItemWidget(frameItem, 3, newWidgetOffset)

            if self.addTimeLine:
                self.addKeyToTimePort(listFramesViewPort)

            vh = self.uiFramesTW.header()
            vh.setStretchLastSection(False)

            QtCompat.QHeaderView.setSectionResizeMode(vh, STRETCH)
            QtCompat.QHeaderView.setSectionResizeMode(vh, 0, STRETCH)
            self.uiFramesTW.setColumnWidth(1, 20)
            QtCompat.QHeaderView.setSectionResizeMode(vh, 1, FIXED)
            self.uiFramesTW.setColumnWidth(2, 50)
            QtCompat.QHeaderView.setSectionResizeMode(vh, 2, FIXED)
            self.uiFramesTW.setColumnWidth(3, 50)
            QtCompat.QHeaderView.setSectionResizeMode(vh, 3, FIXED)
            cmds.evalDeferred(partial(self.uiFramesTW.setColumnWidth, 1, 20))
            cmds.evalDeferred(partial(self.uiFramesTW.setColumnWidth, 2, 50))
            cmds.evalDeferred(partial(self.uiFramesTW.setColumnWidth, 3, 50))

    def refreshListPoses(self, selectLast=False):
        channelItem = None
        with extraWidgets.toggleBlockSignals([self.uiPosesTW]):
            self.currentPose = ""
            self.uiPosesTW.clear()
            self.uiFramesTW.clear()

            self.uiPosesTW.setColumnCount(3)
            self.uiPosesTW.setHeaderLabels(["pose", "gain", "offset"])

            listPoses = cmds.blurSculpt(
                self.currentBlurNode, query=True, listPoses=True
            )
            if not listPoses:
                return
            dicVal = {"blurNode": self.currentBlurNode}

            posesIndices = list(
                map(
                    int,
                    cmds.getAttr(self.currentBlurNode + ".poses", multiIndices=True),
                )
            )
            for logicalInd in posesIndices:
                dicVal["indPose"] = logicalInd
                thePose = cmds.getAttr(
                    "{blurNode}.poses[{indPose}].poseName".format(**dicVal)
                )

                channelItem = QtWidgets.QTreeWidgetItem()
                channelItem.setText(0, thePose)
                channelItem.setText(1, "0.")
                channelItem.setText(2, "0.")

                channelItem.setFlags(
                    channelItem.flags()
                    | QtCore.Qt.ItemFlag.ItemIsUserCheckable
                    | QtCore.Qt.ItemFlag.ItemIsSelectable
                    | QtCore.Qt.ItemFlag.ItemIsEditable
                )

                # store the logical index
                dicVal["indPose"] = logicalInd
                checkState = cmds.getAttr(
                    "{blurNode}.poses[{indPose}].poseEnabled".format(**dicVal)
                )
                if checkState:
                    channelItem.setCheckState(0, QtCore.Qt.CheckState.Checked)
                else:
                    channelItem.setCheckState(0, QtCore.Qt.CheckState.Unchecked)

                self.uiPosesTW.addTopLevelItem(channelItem)
                # store for delation
                channelItem.setData(
                    0,
                    QtCore.Qt.ItemDataRole.UserRole,
                    "{blurNode}.poses[{indPose}]".format(**dicVal),
                )

                newWidgetGain = extraWidgets.SpinnerWidget(
                    "{blurNode}.poses[{indPose}].poseGain".format(**dicVal),
                    singleStep=0.1,
                    precision=2,
                )
                newWidgetGain.setMinimumHeight(20)
                newWidgetOffset = extraWidgets.SpinnerWidget(
                    "{blurNode}.poses[{indPose}].poseOffset".format(**dicVal),
                    singleStep=0.1,
                    precision=2,
                )
                self.uiPosesTW.setItemWidget(channelItem, 1, newWidgetGain)
                self.uiPosesTW.setItemWidget(channelItem, 2, newWidgetOffset)

            vh = self.uiPosesTW.header()
            vh.setStretchLastSection(False)
            # Qt.py compat
            QtCompat.QHeaderView.setSectionResizeMode(vh, STRETCH)
            QtCompat.QHeaderView.setSectionResizeMode(vh, 0, STRETCH)

            self.uiPosesTW.setColumnWidth(1, 50)
            QtCompat.QHeaderView.setSectionResizeMode(vh, 1, FIXED)
            self.uiPosesTW.setColumnWidth(2, 50)
            QtCompat.QHeaderView.setSectionResizeMode(vh, 2, FIXED)
            cmds.evalDeferred(partial(self.uiPosesTW.setColumnWidth, 1, 50))
            cmds.evalDeferred(partial(self.uiPosesTW.setColumnWidth, 2, 50))

        if len(listPoses) > 0:
            if selectLast:
                if channelItem is not None:
                    self.uiPosesTW.setCurrentItem(channelItem)
            else:
                top = self.uiPosesTW.topLevelItem(0)
                if top is not None:
                    self.uiPosesTW.setCurrentItem(top)

    def changedSelection(self, item, column):
        self.currentBlurNode = str(item.text(0))
        self.currentGeometries, self.currentGeometriesIndices = self.getGeom(
            self.currentBlurNode, transform=True
        )
        self.blurTimeSlider.deleteKeys()
        self.uiEnvelopeWg.move(50, 0)
        self.uiEnvelopeWg.resize(50, 18)

        if not self.treeHasMultiSelection:
            self.uiEnvelopeWg.doConnectAttrSpinner(self.currentBlurNode + ".envelope")
            self.refreshListPoses()
        else:
            selectedItems = [
                el.text(0) + ".envelope" for el in self.uiBlurNodesTW.selectedItems()
            ]
            selectedItems.append(self.currentBlurNode + ".envelope")
            selectedItems = list(set(selectedItems))
            self.uiEnvelopeWg.doConnectAttrSpinner(selectedItems)

        self.uiEnvelopeWg.theSpinner.setRange(0, 1)

    def fillTreeOfBlurNodes(self):
        with extraWidgets.toggleBlockSignals([self.uiBlurNodesTW]):
            self.uiBlurNodesTW.clear()
            self.uiBlurNodesTW.setColumnCount(2)
            self.uiBlurNodesTW.setHeaderLabels(["blurSculpt", "mesh"])
            self.uiBlurNodesTW.setExpandsOnDoubleClick(False)

            blurNodes = cmds.ls(type="blurSculpt")
            blurNodesSorted = []
            for blrNode in blurNodes:
                geos, _geoIndices = self.getGeom(blrNode, transform=True)
                if geos:
                    blurNodesSorted.append((" - ".join(geos), blrNode))
            blurNodesSorted.sort()

            for geom, blrNode in blurNodesSorted:
                channelItem = QtWidgets.QTreeWidgetItem()
                channelItem.setText(0, blrNode)
                channelItem.setText(1, geom)
                self.uiBlurNodesTW.addTopLevelItem(channelItem)

        for i in range(2):
            self.uiBlurNodesTW.resizeColumnToContents(i)

    def doubleClickChannel(self, item, column):
        blurNode = str(item.text(0))
        if column == 1:
            geos, _geosIndices = self.getGeom(blurNode, transform=True)
            toSelect = geos
        else:
            toSelect = blurNode
        cmds.select(toSelect)

    def getGeom(self, currentBlurNode, transform=False):
        lstMeshes = cmds.deformer(currentBlurNode, query=True, geometry=True)
        if transform and lstMeshes:
            lstMeshes = [
                cmds.listRelatives(msh, path=True, parent=True)[0] for msh in lstMeshes
            ]
        lstIndices = cmds.deformer(currentBlurNode, query=True, geometryIndices=True)
        return (lstMeshes, lstIndices)

    def doSelectBlurNode(self, theBlurNode):
        print(f" doSelectBlurNode [{theBlurNode}]")

        blurNodes = []
        for ind in range(self.uiBlurNodesTW.topLevelItemCount()):
            item = self.uiBlurNodesTW.topLevelItem(ind)
            val = ""
            if item is not None:
                val = item.text(0)
            blurNodes.append(val)

        if theBlurNode in blurNodes:
            ind = blurNodes.index(theBlurNode)
            item = self.uiBlurNodesTW.topLevelItem(ind)
            if item is not None:
                self.uiBlurNodesTW.setCurrentItem(item)
                self.changedSelection(item, 0)

    def selectFromScene(self):
        currentSel = cmds.ls(selection=True)
        if len(currentSel) == 1:
            self.uiBlurNodesTW.setSelectionMode(
                QtWidgets.QAbstractItemView.SelectionMode.SingleSelection
            )
            self.treeHasMultiSelection = False
            obj = currentSel
            hist = cmds.listHistory(obj)
            blurSculpts = []
            if hist:
                blurSculpts = cmds.ls(hist, type="blurSculpt")

            if hist and blurSculpts:
                self.doSelectBlurNode(blurSculpts[0])
            else:
                self.uiBlurNodesTW.selectionModel().clearSelection()
                with extraWidgets.toggleBlockSignals(
                    [self.uiBlurNodesTW, self.uiPosesTW, self.uiFramesTW]
                ):
                    self.currentPose = ""
                    self.currentGeom = ""
                    self.uiPosesTW.clear()
                    self.uiFramesTW.clear()
                    self.uiPosesTW.setColumnCount(3)
                    self.uiPosesTW.setHeaderLabels(["pose", "gain", "offset"])

    # ----------------------- EDIT MODE  --------------------------------------------------
    def enterEditMode(self):
        self.resForDuplicate = []
        geoAndIndex = list(zip(self.currentGeometries, self.currentGeometriesIndices))
        for geo, geoIndex in geoAndIndex:
            nameSpaceSplit = geo.split(":")
            dupName = "EDIT_" + nameSpaceSplit[-1]
            dup = cmds.duplicate(geo, name=dupName)[0]
            cmds.makeIdentity(
                dup,
                apply=True,
                translate=False,
                rotate=True,
                scale=False,
                normal=0,
                preserveNormals=True,
            )
            cmds.addAttr(dup, longName="blurSculptNode", dataType="string")
            cmds.setAttr(dup + ".blurSculptNode", edit=True, keyable=True)
            cmds.setAttr(dup + ".blurSculptNode", self.currentBlurNode, type="string")
            cmds.addAttr(dup, longName="sourceMesh", dataType="string")
            cmds.setAttr(dup + ".sourceMesh", edit=True, keyable=True)
            cmds.setAttr(dup + ".sourceMesh", geo, type="string")
            cmds.addAttr(dup, longName="blurSculptIndex", attributeType="long")
            cmds.setAttr(dup + ".blurSculptIndex", edit=True, keyable=True)
            cmds.setAttr(dup + ".blurSculptIndex", geoIndex)
            self.resForDuplicate.append(dup)

        cmds.select(self.currentGeometries)
        cmds.HideSelectedObjects()
        cmds.select(self.resForDuplicate)

    def exitEditMode(self):
        listResForDuplicate = cmds.ls(self.resForDuplicate)
        if not self.keepShapes and listResForDuplicate:
            cmds.delete(listResForDuplicate)
            self.resForDuplicate = []
            doRename = False
        else:
            doRename = True

        if doRename and listResForDuplicate:
            for geo in listResForDuplicate:
                poseName = cmds.getAttr(self.currentPose + ".poseName")
                geoIndex = (
                    cmds.getAttr(geo + ".blurSculptIndex")
                    if cmds.attributeQuery("blurSculptIndex", node=geo, exists=True)
                    else -1
                )
                if geoIndex > -1:
                    newName = f"{self.currentBlurNode}_Ind{geoIndex}_{poseName}_f{int(cmds.currentTime(q=True))}_"
                else:
                    newName = f"{self.currentBlurNode}_{poseName}_f{int(cmds.currentTime(q=True))}_"
                cmds.rename(geo, newName)
            self.resForDuplicate = []

        cmds.showHidden(self.currentGeometries, above=True)
        cmds.selectMode(object=True)

    # ------------------- REFRESH ----------------------------------------------------

    def refresh(self, selectTime=False, selTime=0.0):
        with extraWidgets.toggleBlockSignals(
            [self.uiBlurNodesTW, self.uiPosesTW, self.uiFramesTW]
        ):
            self.uiPosesTW.clear()
            self.uiFramesTW.clear()

            currentPose = self.currentPose

            self.uiPosesTW.setColumnCount(3)
            self.uiPosesTW.setHeaderLabels(["pose", "gain", "offset"])
            self.uiFramesTW.setColumnCount(4)
            self.uiFramesTW.setHeaderLabels(["frame", "\u00d8", "gain", "offset"])

            self.fillTreeOfBlurNodes()

            blurNodes = []
            for ind in range(self.uiBlurNodesTW.topLevelItemCount()):
                item = self.uiBlurNodesTW.topLevelItem(ind)
                if item is not None:
                    blurNodes.append(item.text(0))

            if self.currentBlurNode in blurNodes:
                ind = blurNodes.index(self.currentBlurNode)
                item = self.uiBlurNodesTW.topLevelItem(ind)
                if item is not None:
                    self.uiBlurNodesTW.setCurrentItem(item)
                    self.changedSelection(item, 0)

                foundPose = False
                for i in range(self.uiPosesTW.topLevelItemCount()):
                    itemPose = self.uiPosesTW.topLevelItem(i)
                    if itemPose is None:
                        continue
                    thePose = str(itemPose.data(0, QtCore.Qt.ItemDataRole.UserRole))
                    if thePose == currentPose:
                        foundPose = True
                        self.uiPosesTW.setCurrentItem(itemPose)
                        break
                if not foundPose and currentPose != "":
                    self.currentPose = ""
                    self.uiPosesTW.selectionModel().clearSelection()

            else:
                self.currentBlurNode = ""
                self.currentGeom = ""
                self.currentPose = ""

        if selectTime:
            self.selectFrameTime(selTime)

    def resizePoseInfo(self, checkState):
        if checkState:
            self.uiPoseGB.setMaximumHeight(1000)
        else:
            self.uiPoseGB.setMaximumHeight(20)

    # ------------------- POPUP ----------------------------------------------------
    def create_popup_menu(self):

        ssa = []  # single select actions
        ssa.append(
            self.popup_menu.addAction(
                utils.ICONS["toFrame"], "JumpToFrame (Middle click)", self.jumpToFrame
            )
        )
        ssa.append(
            self.popup_menu.addAction(
                "Duplicate frame (Ctrl Drag in timeLine)", self.doDuplicate
            )
        )
        ssa.append(
            self.popup_menu.addAction("Select influenced vertices", self.selectVertices)
        )
        ssa.append(self.popup_menu.addSeparator())
        ssa.append(
            self.popup_menu.addAction(
                "Set vertices to  " + "\u00d8" + "  blank   (NO UNDO)",
                self.removeSelectedVerticesFromFrame,
            )
        )
        ssa.append(
            self.popup_menu.addAction(
                "Set vertices to inbetween (NO UNDO)",
                self.setSelectedVerticestoInBetweenFrame,
            )
        )
        ssa.append(self.popup_menu.addSeparator())
        ssa.append(self.popup_menu.addAction("Copy deltas", self.deltasCopy))

        pa = []  # paste actions
        pa.append(self.popup_menu.addAction("Paste deltas", self.deltasPaste))
        pa.append(self.popup_menu.addSeparator())

        self.popup_menu.addAction("Bake gain", partial(self.bake, "gain"))
        self.popup_menu.addAction("Bake offset", partial(self.bake, "offset"))
        self.popup_menu.addSeparator()
        self.popup_menu.addAction(
            utils.ICONS["Delete"], "Delete (NO UNDO)", self.delete_frame
        )

        self._single_select_actions = ssa
        self._paste_actions = pa

        newAction = self.popup_option.addAction("keep Shapes", self.doKeepShapes)
        assert newAction is not None
        newAction.setCheckable(True)

        self.popup_option.addSeparator()
        self.popup_option.addAction(
            utils.ICONS["backUp"], "BackUp all Shapes", self.backUp
        )
        self.popup_option.addAction(
            utils.ICONS["restore"], "Restore from backUp", self.restoreBackUp
        )
        self.popup_option.addSeparator()
        self.popup_option.addAction("Store xml file", self.callSaveXml)
        self.popup_option.addAction("Retrieve xml file", self.callOpenXml)
        self.popup_option.addSeparator()
        self._doff_Action = self.popup_option.addAction(
            f"Set distance offset [{self.offset}]", self.setDistanceOffset
        )

        setChecked = False
        if cmds.optionVar(exists="blurScluptKeep"):
            setChecked = cmds.optionVar(query="blurScluptKeep") == 1
        self.keepShapes = setChecked
        newAction.setChecked(setChecked)

        self.uiOptionsBTN.mousePressEvent = self.popMenuMousePressEvent

    def setDistanceOffset(self):
        cmds.promptDialog(message="set distance", text=f"{self.offset}")
        val = cmds.promptDialog(query=True, text=True)
        try:
            val = float(val)
            self.offset = val

            if self._doff_Action is not None:
                self._doff_Action.setText(f"Set distance offset [{self.offset}]")
            cmds.optionVar(floatValue=["blurScluptOffset", self.offset])
        except Exception:
            pass

    def popMenuMousePressEvent(self, event):
        self.popup_option.exec_(event.globalPos())

    def storeXmlFileOfPoses(self):
        sceneName = cmds.file(query=True, sceneName=True)
        splt = sceneName.split("/")
        startDir = "/".join(splt[:-1])
        res = cmds.fileDialog2(
            fileMode=0,
            dialogStyle=1,
            caption="save data",
            startingDirectory=startDir,
        )
        if res:
            destinationFile = res.pop()
            if not destinationFile.endswith(".xml"):
                destinationFile = destinationFile.split(".")[0] + ".xml"

        else:
            return

        with extraWidgets.WaitCursorCtxt():
            doc = minidom.Document()
            ALL_tag = doc.createElement("ALL")
            doc.appendChild(ALL_tag)
            created_tag = self.storeInfoBlurSculpt(doc, self.currentBlurNode)
            ALL_tag.appendChild(created_tag)

            with codecs.open(destinationFile, "w", "utf-8") as out:
                doc.writexml(out, indent="\n", addindent="\t", newl="")

    def retrieveXml(self):
        sceneName = cmds.file(query=True, sceneName=True)
        splt = sceneName.split("/")
        startDir = "/".join(splt[:-1])
        res = cmds.fileDialog2(
            fileMode=1,
            dialogStyle=1,
            caption="retrieve data",
            startingDirectory=startDir,
        )

        if res:
            with extraWidgets.WaitCursorCtxt():
                sourceFile = res.pop()
                if os.path.isfile(sourceFile):
                    tree = ElementTree.parse(sourceFile)
                    root = tree.getroot()
                    self.retrieveblurXml(root)

    def retrieveblurXml(self, root):
        dicVal = {"blurNode": self.currentBlurNode}

        pses = cmds.getAttr(self.currentBlurNode + ".poses", multiIndices=True)
        dicPoses = {}
        newInd = 0
        if pses:
            posesIndices = list(map(int, pses))
            for logicalInd in posesIndices:
                dicVal["indPose"] = logicalInd
                poseName = cmds.getAttr(
                    "{blurNode}.poses[{indPose}].poseName".format(**dicVal)
                )
                dicPoses[poseName] = logicalInd
            newInd = max(posesIndices) + 1

        for blurNode_tag in list(iter(root)):
            blurName = blurNode_tag.get("name")
            print(blurName)
            for pose_tag in list(iter(blurNode_tag)):
                poseName = pose_tag.get("poseName")
                print(poseName)

                # access the pose Index
                if poseName not in dicPoses:  # create it
                    dicVal["indPose"] = newInd
                    cmds.setAttr(
                        "{blurNode}.poses[{indPose}].poseName".format(**dicVal),
                        poseName,
                        type="string",
                    )
                    dicPoses[poseName] = newInd
                    newInd += 1
                    # do the connection and type
                    poseEnabled = pose_tag.get("poseEnabled") == "True"
                    poseGain = float(pose_tag.get("poseGain"))
                    poseOffset = float(pose_tag.get("poseOffset"))
                    cmds.setAttr(
                        "{blurNode}.poses[{indPose}].poseEnabled".format(**dicVal),
                        poseEnabled,
                    )
                    cmds.setAttr(
                        "{blurNode}.poses[{indPose}].poseGain".format(**dicVal),
                        poseGain,
                    )
                    cmds.setAttr(
                        "{blurNode}.poses[{indPose}].poseOffset".format(**dicVal),
                        poseOffset,
                    )

                    deformType = int(pose_tag.get("deformType"))
                    cmds.setAttr(
                        "{blurNode}.poses[{indPose}].deformationType".format(**dicVal),
                        deformType,
                    )
                    poseMatrixConn = pose_tag.get("poseMatrix")
                    if cmds.objExists(poseMatrixConn):
                        try:
                            cmds.connectAttr(
                                poseMatrixConn,
                                "{blurNode}.poses[{indPose}].poseMatrix".format(
                                    **dicVal
                                ),
                                force=True,
                            )
                        except RuntimeError:
                            pass
                else:
                    dicVal["indPose"] = dicPoses[poseName]

                dicFrames = {}
                newFrameInd = 0
                listDeformationsIndices = cmds.getAttr(
                    "{blurNode}.poses[{indPose}].deformations".format(**dicVal),
                    multiIndices=True,
                )
                if listDeformationsIndices:
                    for logicalFrameIndex in listDeformationsIndices:
                        frame = cmds.getAttr(
                            "{blurNode}.poses[{indPose}].deformations[{frameInd}].frame".format(
                                **dicVal
                            )
                        )
                        dicFrames[frame] = logicalFrameIndex
                    newFrameInd = max(listDeformationsIndices) + 1

                for frame_tag in list(iter(pose_tag)):
                    frame = float(frame_tag.get("frame"))
                    if frame not in dicFrames:
                        dicVal["frameInd"] = newFrameInd
                        newFrameInd += 1

                        gain = float(frame_tag.get("gain"))
                        offset = float(frame_tag.get("offset"))
                        frameEnabled = frame_tag.get("frameEnabled") == "True"
                        cmds.setAttr(
                            "{blurNode}.poses[{indPose}].deformations[{frameInd}].gain".format(
                                **dicVal
                            ),
                            gain,
                        )
                        cmds.setAttr(
                            "{blurNode}.poses[{indPose}].deformations[{frameInd}].offset".format(
                                **dicVal
                            ),
                            offset,
                        )
                        cmds.setAttr(
                            "{blurNode}.poses[{indPose}].deformations[{frameInd}].frameEnabled".format(
                                **dicVal
                            ),
                            frameEnabled,
                        )
                        cmds.setAttr(
                            "{blurNode}.poses[{indPose}].deformations[{frameInd}].frame".format(
                                **dicVal
                            ),
                            frame,
                        )
                    else:
                        dicVal["frameInd"] = dicFrames[frame]
                        # first clear
                        frameName = "{blurNode}.poses[{indPose}].deformations[{frameInd}]".format(
                            **dicVal
                        )
                        mvtIndices = cmds.getAttr(
                            frameName + ".vectorMovements", multiIndices=True
                        )
                        if mvtIndices:
                            mvtIndices = list(map(int, mvtIndices))
                            for indVtx in mvtIndices:
                                cmds.removeMultiInstance(
                                    frameName + f".vectorMovements[{indVtx}]",
                                    b=True,
                                )

                    vector_tag = next(iter(frame_tag))
                    for vectag in list(iter(vector_tag)):
                        index = int(vectag.get("index"))
                        dicVal["vecInd"] = index
                        value = vectag.get("value")
                        floatVal = list(map(float, value[1:-1].split(", ")))
                        cmds.setAttr(
                            "{blurNode}.poses[{indPose}].deformations[{frameInd}].vectorMovements[{vecInd}]".format(
                                **dicVal
                            ),
                            *floatVal,
                        )

    def storeInfoBlurSculpt(self, doc, blurNode, inputPoseFramesIndices=None):
        blurNode_tag = doc.createElement("blurSculpt")
        blurNode_tag.setAttribute("name", blurNode)
        geos, geoIndices = self.getGeom(blurNode, transform=True)
        # geom
        geom = " - ".join(geos)
        geomIndices = " - ".join(map(str, geoIndices))
        blurNode_tag.setAttribute("geom", geom)
        blurNode_tag.setAttribute("geomIndices", geomIndices)
        nbVertices = cmds.polyEvaluate(geom, vertex=True)
        blurNode_tag.setAttribute("nbVertices", nbVertices)

        listPoses = cmds.blurSculpt(blurNode, query=True, listPoses=True)
        if not listPoses:
            return blurNode_tag
        dicVal = {"blurNode": blurNode}

        posesIndices = list(
            map(int, cmds.getAttr(blurNode + ".poses", multiIndices=True))
        )
        if inputPoseFramesIndices:
            posesIndices = list(inputPoseFramesIndices.keys())

        # first store positions
        for logicalInd in posesIndices:
            dicVal["indPose"] = logicalInd

            thePose = cmds.getAttr(
                "{blurNode}.poses[{indPose}].poseName".format(**dicVal)
            )
            poseAttr = "{blurNode}.poses[{indPose}].poseEnabled".format(**dicVal)
            poseGain = "{blurNode}.poses[{indPose}].poseGain".format(**dicVal)
            poseOffset = "{blurNode}.poses[{indPose}].poseOffset".format(**dicVal)
            isEnabled = cmds.getAttr(poseAttr)
            poseGainVal = cmds.getAttr(poseGain)
            poseOffsetVal = cmds.getAttr(poseOffset)

            pose_tag = doc.createElement("pose")
            pose_tag.setAttribute("poseEnabled", str(isEnabled))
            pose_tag.setAttribute("poseGain", str(poseGainVal))
            pose_tag.setAttribute("poseOffset", str(poseOffsetVal))
            pose_tag.setAttribute("poseName", str(thePose))

            blurNode_tag.appendChild(pose_tag)

            deformType = cmds.getAttr(
                "{blurNode}.poses[{indPose}].deformationType".format(**dicVal)
            )
            pose_tag.setAttribute("deformType", str(deformType))

            inConnections = cmds.listConnections(
                "{blurNode}.poses[{indPose}].poseMatrix".format(**dicVal),
                source=True,
                destination=False,
                plugs=True,
            )
            if not inConnections:
                val = "N/A"
            else:
                val = inConnections[0]
            pose_tag.setAttribute("poseMatrix", str(val))

            listDeformationsIndices = cmds.getAttr(
                "{blurNode}.poses[{indPose}].deformations".format(**dicVal),
                multiIndices=True,
            )
            if inputPoseFramesIndices:
                listDeformationsIndices = inputPoseFramesIndices[logicalInd]

            if not listDeformationsIndices:
                continue

            for logicalFrameIndex in listDeformationsIndices:
                dicVal["frameInd"] = logicalFrameIndex
                frame = cmds.getAttr(
                    "{blurNode}.poses[{indPose}].deformations[{frameInd}].frame".format(
                        **dicVal
                    )
                )

                # store vals
                gain = (
                    "{blurNode}.poses[{indPose}].deformations[{frameInd}].gain".format(
                        **dicVal
                    )
                )
                offset = "{blurNode}.poses[{indPose}].deformations[{frameInd}].offset".format(
                    **dicVal
                )
                gainVal = cmds.getAttr(gain)
                offsetVal = cmds.getAttr(offset)

                frameEnabled = "{blurNode}.poses[{indPose}].deformations[{frameInd}].frameEnabled".format(
                    **dicVal
                )
                frameEnabledVal = cmds.getAttr(frameEnabled)

                frame_tag = doc.createElement("frame")
                frame_tag.setAttribute("frame", str(frame))
                frame_tag.setAttribute("gain", str(gainVal))
                frame_tag.setAttribute("offset", str(offsetVal))
                frame_tag.setAttribute("frameEnabled", str(frameEnabledVal))

                pose_tag.appendChild(frame_tag)
                #####################################################################

                storedVectorsIndices = (
                    cmds.getAttr(
                        "{blurNode}.poses[{indPose}].deformations[{frameInd}].storedVectors".format(
                            **dicVal
                        ),
                        multiIndices=True,
                    )
                    or []
                )
                storeVectore_tag = doc.createElement("storedVectors")
                frame_tag.appendChild(storeVectore_tag)

                for indexGeo in storedVectorsIndices:
                    dicVal["indexGeo"] = indexGeo
                    indicesVectorMvt = cmds.getAttr(
                        "{blurNode}.poses[{indPose}].deformations[{frameInd}].storedVectors[{indexGeo}].multiVectorMovements".format(
                            **dicVal
                        ),
                        multiIndices=True,
                    )
                    if indicesVectorMvt:
                        vector_tag = doc.createElement("multiVectorMovements")
                        vector_tag.setAttribute("indexGeo", str(indexGeo))
                        for vecInd in indicesVectorMvt:
                            dicVal["vecInd"] = vecInd
                            (mvt,) = cmds.getAttr(
                                "{blurNode}.poses[{indPose}].deformations[{frameInd}].storedVectors[{indexGeo}].multiVectorMovements[{vecInd}]".format(
                                    **dicVal
                                )
                            )
                            vectag = doc.createElement("vectorMovements")
                            vectag.setAttribute("index", str(vecInd))
                            vectag.setAttribute("value", str(mvt))
                            vector_tag.appendChild(vectag)
                        storeVectore_tag.appendChild(vector_tag)

        return blurNode_tag

    def backUp(self, withBlendShape=True):
        selectedItems = [el.text(0) for el in self.uiBlurNodesTW.selectedItems()]
        createdShapes = []
        with extraWidgets.MayaProgressBar(
            maxValue=len(selectedItems),
            status="backUp ...",
            QTprogress=self.progressBar,
            frontWindow=False,
        ) as pBar:
            for theBlurNode in selectedItems:
                if not pBar.update():
                    break
                blurGrp = cmds.createNode("transform", name=f"{theBlurNode}_")

                geos, geoIndices = self.getGeom(theBlurNode, transform=True)
                geom = " - ".join(geos)
                geomIndices = " - ".join(map(str, geoIndices))
                indicesMeshes = sorted(zip(geos, geoIndices))
                blurNodeIndexToMesh = {}
                for msh, ind in indicesMeshes:
                    blurNodeIndexToMesh[ind] = msh
                # -------------------------------------

                cmds.addAttr(blurGrp, longName="meshName", dataType="string")
                cmds.setAttr(blurGrp + ".meshName", edit=True, keyable=True)
                cmds.setAttr(blurGrp + ".meshName", geom, type="string")

                cmds.addAttr(blurGrp, longName="meshIndices", dataType="string")
                cmds.setAttr(blurGrp + ".meshIndices", edit=True, keyable=True)
                cmds.setAttr(blurGrp + ".meshIndices", geomIndices, type="string")

                listPoses = cmds.blurSculpt(theBlurNode, query=True, listPoses=True)
                if not listPoses:
                    return
                dicVal: dict[str, Any] = {"blurNode": theBlurNode}

                posesIndices = list(
                    map(int, cmds.getAttr(theBlurNode + ".poses", multiIndices=True))
                )
                # first store positions
                storedStates = {}
                for logicalInd in posesIndices:
                    dicVal["indPose"] = logicalInd
                    poseAttr = "{blurNode}.poses[{indPose}].poseEnabled".format(
                        **dicVal
                    )
                    isEnabled = cmds.getAttr(poseAttr)
                    cmds.setAttr(poseAttr, False)

                    storedStates[poseAttr] = isEnabled

                    poseGain = "{blurNode}.poses[{indPose}].poseGain".format(**dicVal)
                    poseOffset = "{blurNode}.poses[{indPose}].poseOffset".format(
                        **dicVal
                    )
                    poseGainVal = cmds.getAttr(poseGain)
                    poseOffsetVal = cmds.getAttr(poseOffset)
                    cmds.setAttr(poseGain, 1.0)
                    cmds.setAttr(poseOffset, 0.0)

                    storedStates[poseGain] = poseGainVal
                    storedStates[poseOffset] = poseOffsetVal

                for logicalInd in posesIndices:
                    dicVal["indPose"] = logicalInd
                    thePose = cmds.getAttr(
                        "{blurNode}.poses[{indPose}].poseName".format(**dicVal)
                    )
                    thePoseGrp = cmds.createNode(
                        "transform",
                        name=f"{theBlurNode}_{thePose}_",
                        parent=blurGrp,
                    )

                    cmds.addAttr(
                        thePoseGrp,
                        longName="deformationType",
                        attributeType="enum",
                        enumName="local:tangent:",
                    )
                    cmds.setAttr(
                        thePoseGrp + ".deformationType", edit=True, keyable=True
                    )
                    deformType = cmds.getAttr(
                        "{blurNode}.poses[{indPose}].deformationType".format(**dicVal)
                    )
                    cmds.setAttr(thePoseGrp + ".deformationType", deformType)

                    inConnections = cmds.listConnections(
                        "{blurNode}.poses[{indPose}].poseMatrix".format(**dicVal),
                        source=True,
                        destination=False,
                        plugs=True,
                    )
                    if not inConnections:
                        val = "N/A"
                    else:
                        val = inConnections[0]
                    cmds.addAttr(thePoseGrp, longName="poseMatrix", dataType="string")
                    cmds.setAttr(thePoseGrp + ".poseMatrix", edit=True, keyable=True)
                    cmds.setAttr(thePoseGrp + ".poseMatrix", val, type="string")

                    listDeformationsIndices = cmds.getAttr(
                        "{blurNode}.poses[{indPose}].deformations".format(**dicVal),
                        multiIndices=True,
                    )
                    if not listDeformationsIndices:
                        continue
                    poseAttr = "{blurNode}.poses[{indPose}].poseEnabled".format(
                        **dicVal
                    )
                    cmds.setAttr(poseAttr, True)

                    # add attributes -------------------------------------------------------------------------------------
                    for att in ["poseGain", "poseOffset", "poseEnabled"]:
                        if att == "poseEnabled":
                            cmds.addAttr(thePoseGrp, longName=att, attributeType="bool")
                        else:
                            cmds.addAttr(
                                thePoseGrp, longName=att, attributeType="float"
                            )
                        cmds.setAttr(thePoseGrp + "." + att, edit=True, keyable=True)
                        dicVal["att"] = att
                        realAtt = "{blurNode}.poses[{indPose}].{att}".format(**dicVal)
                        val = storedStates[realAtt]  # cmds.getAttr (realAtt)
                        cmds.setAttr(thePoseGrp + "." + att, val)
                        inConn = cmds.listConnections(
                            realAtt,
                            source=True,
                            destination=False,
                            connections=True,
                            skipConversionNodes=False,
                        )
                        if inConn:
                            cmds.connectAttr(inConn[0], thePoseGrp + "." + att)

                    # for all frames -------------------------------------------------------------------------------------
                    for logicalFrameIndex in listDeformationsIndices:
                        dicVal["frameInd"] = logicalFrameIndex
                        frame = cmds.getAttr(
                            "{blurNode}.poses[{indPose}].deformations[{frameInd}].frame".format(
                                **dicVal
                            )
                        )

                        # store vals --------------------------------------------------------------------------------------------
                        gain = "{blurNode}.poses[{indPose}].deformations[{frameInd}].gain".format(
                            **dicVal
                        )
                        offset = "{blurNode}.poses[{indPose}].deformations[{frameInd}].offset".format(
                            **dicVal
                        )
                        gainVal = cmds.getAttr(gain)
                        offsetVal = cmds.getAttr(offset)
                        cmds.setAttr(gain, 1.0)
                        cmds.setAttr(offset, 0.0)

                        storedStates[gain] = gainVal
                        storedStates[offset] = offsetVal

                        frameEnabled = "{blurNode}.poses[{indPose}].deformations[{frameInd}].frameEnabled".format(
                            **dicVal
                        )
                        frameEnabledVal = cmds.getAttr(frameEnabled)
                        cmds.setAttr(frameEnabled, True)

                        storedStates[frameEnabled] = frameEnabledVal
                        # end vals --------------------------------------------------------------------------------------------
                        cmds.currentTime(frame)

                        frameName = f"{theBlurNode}_{thePose}_f{int(frame)}_"
                        theFrameGrp = cmds.createNode(
                            "transform", name=frameName, parent=thePoseGrp
                        )

                        storedVectorsIndices = (
                            cmds.getAttr(
                                "{blurNode}.poses[{indPose}].deformations[{frameInd}].storedVectors".format(
                                    **dicVal
                                ),
                                multiIndices=True,
                            )
                            or []
                        )
                        for indGeo in storedVectorsIndices:
                            if indGeo in geoIndices:  # if it's actually valid
                                theGeo = blurNodeIndexToMesh[int(indGeo)]
                                theGeoShortName = theGeo.split(":")[-1]
                                frameGeoName = f"{theBlurNode}_{thePose}_f{int(frame)}_{theGeoShortName}"
                                if withBlendShape:
                                    (deform,) = cmds.duplicate(theGeo, name="deform")
                                    cmds.setAttr(theBlurNode + ".envelope", 0)
                                    (frameDup,) = cmds.duplicate(
                                        theGeo, name=frameGeoName
                                    )
                                    cmds.setAttr(theBlurNode + ".envelope", 1)
                                    (newBS,) = cmds.blendShape(deform, frameDup)
                                    cmds.setAttr(newBS + ".w[0]", 1)
                                    cmds.delete(
                                        cmds.ls(
                                            cmds.listHistory(newBS),
                                            type="tweak",
                                        )
                                    )
                                    cmds.delete(deform)
                                else:
                                    (frameDup,) = cmds.duplicate(
                                        theGeo, name=frameGeoName
                                    )

                                cmds.addAttr(
                                    frameDup,
                                    longName="blurSculptNode",
                                    dataType="string",
                                )
                                cmds.setAttr(
                                    frameDup + ".blurSculptNode",
                                    edit=True,
                                    keyable=True,
                                )
                                cmds.setAttr(
                                    frameDup + ".blurSculptNode",
                                    theBlurNode,
                                    type="string",
                                )
                                cmds.addAttr(
                                    frameDup,
                                    longName="sourceMesh",
                                    dataType="string",
                                )
                                cmds.setAttr(
                                    frameDup + ".sourceMesh",
                                    edit=True,
                                    keyable=True,
                                )
                                cmds.setAttr(
                                    frameDup + ".sourceMesh",
                                    theGeo,
                                    type="string",
                                )
                                cmds.addAttr(
                                    frameDup,
                                    longName="blurSculptIndex",
                                    attributeType="long",
                                )
                                cmds.setAttr(
                                    frameDup + ".blurSculptIndex",
                                    edit=True,
                                    keyable=True,
                                )
                                cmds.setAttr(frameDup + ".blurSculptIndex", indGeo)

                                frameDup = cmds.parent(frameDup, theFrameGrp)
                                print(frameDup, frameGeoName)
                                cmds.hide(frameDup)
                                frameDup = str(frameDup[0])
                                createdShapes.append(frameDup)
                        # add attributes -------------------------------------------------------------------------------------
                        for att in ["gain", "offset", "frameEnabled"]:
                            if att == "frameEnabled":
                                cmds.addAttr(
                                    theFrameGrp,
                                    longName=att,
                                    attributeType="bool",
                                )
                            else:
                                cmds.addAttr(
                                    theFrameGrp,
                                    longName=att,
                                    attributeType="float",
                                )
                            cmds.setAttr(
                                theFrameGrp + "." + att, edit=True, keyable=True
                            )
                            dicVal["att"] = att
                            realAtt = "{blurNode}.poses[{indPose}].deformations[{frameInd}].{att}".format(
                                **dicVal
                            )
                            val = storedStates[realAtt]  # cmds.getAttr (realAtt)
                            cmds.setAttr(theFrameGrp + "." + att, val)
                            inConn = cmds.listConnections(
                                realAtt,
                                source=True,
                                destination=False,
                                connections=True,
                                skipConversionNodes=False,
                            )
                            if inConn:
                                cmds.connectAttr(inConn[0], theFrameGrp + "." + att)

                # restoreVals
                for attr, val in storedStates.items():
                    cmds.setAttr(attr, val)

        return createdShapes

    def restoreBackUp(self, forceTransform=True):
        theBlurNode = self.currentBlurNode

        geos, _geoIndices = self.getGeom(theBlurNode, transform=True)

        selectedGeometries = [
            el
            for el in cmds.ls(selection=True, transforms=True, long=True)
            if cmds.listRelatives(el, type="mesh")
        ]
        if not selectedGeometries:
            cmds.confirmDialog(title="Fail", message="select geometries to restore")
            return

        dicVal = {"blurNode": theBlurNode}

        posesIndices = cmds.getAttr(theBlurNode + ".poses", multiIndices=True)
        if posesIndices:
            posesIndices = list(map(int, posesIndices))
            poseNames = [
                cmds.getAttr("{blurNode}.poses[{i}].poseName".format(i=i, **dicVal))
                for i in posesIndices
            ]
        else:
            posesIndices = []
            poseNames = [
                cmds.getAttr("{blurNode}.poses[{i}].poseName".format(i=i, **dicVal))
                for i in posesIndices
            ]

        toRestore = {}

        for geom in selectedGeometries:
            (prt,) = cmds.listRelatives(geom, parent=True, path=True) or [None]
            if prt:
                (grp,) = cmds.listRelatives(prt, parent=True, path=True) or [None]
            else:
                grp = None

            geomlongSplitted = geom.split("|")[-1]
            split = geomlongSplitted.split("_")
            poseName = split[1]
            frame = split[2]

            deformedGeometry = "_".join(split[3:]) if len(split) > 3 else ""
            if deformedGeometry not in geos:
                deformedGeometry = geos[0]

            frame = float(frame[1:])

            if cmds.attributeQuery("sourceMesh", node=geom, exists=True):
                sourceMesh = cmds.getAttr(geom + ".sourceMesh")
                if cmds.objExists(sourceMesh):
                    deformedGeometry = sourceMesh

            if poseName not in poseNames:
                local = True
                poseTransform = ""
                if prt and cmds.attributeQuery(
                    "deformationType", node=prt, exists=True
                ):
                    local = cmds.getAttr(prt + ".deformationType") == 0

                self.addNewPose(
                    poseName,
                    local=local,
                    poseTransform=poseTransform,
                    withRefresh=False,
                )

                posesIndices = list(
                    map(int, cmds.getAttr(theBlurNode + ".poses", multiIndices=True))
                )
                poseNames = [
                    cmds.getAttr("{blurNode}.poses[{i}].poseName".format(i=i, **dicVal))
                    for i in posesIndices
                ]
                dicVal["indPose"] = posesIndices[poseNames.index(poseName)]

                # store attributes
                for parentNode in [prt, grp]:
                    if not parentNode:
                        continue

                    if cmds.attributeQuery("poseMatrix", node=parentNode, exists=True):
                        poseMatrixConn = cmds.getAttr(parentNode + ".poseMatrix")
                        if cmds.objExists(poseMatrixConn):
                            try:
                                cmds.connectAttr(
                                    poseMatrixConn,
                                    "{blurNode}.poses[{indPose}].poseMatrix".format(
                                        **dicVal
                                    ),
                                    force=True,
                                )
                            except RuntimeError:
                                pass

                    for att in ["poseGain", "poseOffset", "poseEnabled"]:
                        if cmds.attributeQuery(att, node=parentNode, exists=True):
                            dicVal["att"] = att
                            toRestore[
                                "{blurNode}.poses[{indPose}].{att}".format(**dicVal)
                            ] = parentNode + "." + att
            else:
                dicVal["indPose"] = posesIndices[poseNames.index(poseName)]

            cmds.currentTime(frame)
            if forceTransform:
                newGeomName = cmds.parent(geom, deformedGeometry)
                cmds.makeIdentity(
                    newGeomName,
                    apply=True,
                    translate=True,
                    rotate=True,
                    scale=True,
                    normal=0,
                    preserveNormals=False,
                )
                if prt:
                    (geom,) = cmds.parent(newGeomName, prt)

            # add the pose
            cmds.blurSculpt(
                deformedGeometry,
                blurSculptName=theBlurNode,
                addAtTime=geom,
                poseName=poseName,
                offset=self.offset,
            )
            # find the index of frame
            rootAtt = "{blurNode}.poses[{indPose}].deformations".format(**dicVal)
            allFrames = {
                cmds.getAttr(f"{rootAtt}[{indexFrame}].frame"): indexFrame
                for indexFrame in cmds.getAttr(rootAtt, multiIndices=True)
            }
            dicVal["frameInd"] = allFrames[frame]
            # store attributes
            for parentNode in [prt, geom]:
                if not parentNode:
                    continue
                for att in ["gain", "offset", "frameEnabled"]:
                    if cmds.attributeQuery(att, node=parentNode, exists=True):
                        dicVal["att"] = att
                        toRestore[
                            "{blurNode}.poses[{indPose}].deformations[{frameInd}].{att}".format(
                                **dicVal
                            )
                        ] = parentNode + "." + att

        # restore attributes
        for attDest, attSrc in toRestore.items():
            val = cmds.getAttr(attSrc)
            cmds.setAttr(attDest, val)
            inConn = cmds.listConnections(
                attSrc,
                source=True,
                destination=False,
                connections=True,
                skipConversionNodes=False,
            )
            if inConn:
                cmds.connectAttr(inConn[0], attDest, force=True)

        cmds.evalDeferred(self.refresh)

    def doKeepShapes(self):
        self.keepShapes = self.popup_option.actions()[0].isChecked()
        intVal = 1 if self.keepShapes else 0
        cmds.optionVar(intValue=("blurScluptKeep", intVal))

    def on_context_menu(self, event):
        pos = event.pos()
        globalPos = event.globalPos()
        self.clickedItem = self.uiFramesTW.itemAt(pos)
        nbSelectedFrames = len(self.uiFramesTW.selectedItems())
        self.launchPopupMenu(globalPos, nbSelectedFrames)

    def launchPopupMenu(self, posi, nbSelectedFrames=1):
        self.applyScriptJob = False

        multiSelection = nbSelectedFrames > 1
        somethingSelected = nbSelectedFrames > 0

        for act in self.popup_menu.actions():
            act.setEnabled(somethingSelected)

        for act in self._single_select_actions:
            if act is not None:
                act.setVisible(not multiSelection)

        paste_enabled = self.copiedFrame != ""
        for act in self._paste_actions:
            if act is not None:
                act.setVisible(not multiSelection)
                act.setEnabled(paste_enabled)

        self.popup_menu.exec_(posi)

    def jumpToFrame(self):
        if not self.clickedItem:
            return
        frameIndex = float(self.clickedItem.text(0))
        cmds.currentTime(frameIndex)

    def selectVertices(self):
        if not self.clickedItem:
            return
        frameChannel = str(self.clickedItem.data(0, QtCore.Qt.ItemDataRole.UserRole))
        toSelect = []
        storedVectorsIndices = (
            cmds.getAttr(frameChannel + ".storedVectors", multiIndices=True) or []
        )

        indicesMeshes = sorted(
            zip(self.currentGeometriesIndices, self.currentGeometries)
        )
        indexToMesh = {}
        for ind, msh in indicesMeshes:
            indexToMesh[ind] = msh
        toHilite = []
        for ind in storedVectorsIndices:
            if ind in indexToMesh:
                vertices = cmds.getAttr(
                    frameChannel + f".storedVectors[{ind}].multiVectorMovements",
                    multiIndices=True,
                )
                if vertices:
                    toSelect += [
                        f"{indexToMesh[ind]}.vtx[{el}]" for el in orderMelList(vertices)
                    ]
                    toHilite.append(indexToMesh[ind])

        if toSelect:
            with extraWidgets.WaitCursorCtxt():
                cmds.select(toSelect)
                cmds.hilite(toHilite)
        else:
            cmds.select(clear=True)

    # ------------------- EXTERNAL CALL
    def callAddPose(self):
        self.toRestore = []
        for el in self.__dict__.values():
            try:
                if self.isEnabled():
                    el.setEnabled(False)
                    self.toRestore.append(el)
            except Exception:
                continue

        self.addPoseWin = utils.launchDialog(
            self,
            blurAddPose.BlurAddPose,
            self.addPoseWin,
            modal=False,
            instanced=True,
        )

    def callSaveXml(self):
        self.toRestore = []
        for el in self.__dict__.values():
            try:
                if self.isEnabled():
                    el.setEnabled(False)
                    self.toRestore.append(el)
            except Exception:
                continue

        self.saveXmlWin = utils.launchDialog(
            self,
            storeXml.StoreXml,
            self.saveXmlWin,
            modal=False,
            instanced=True,
        )

        self.saveXmlWin.setEnabled(True)
        self.saveXmlWin.setUpFilePicker(store=True)
        if self.treeHasMultiSelection:
            selectedItems = [el.text(0) for el in self.uiBlurNodesTW.selectedItems()]
            self.saveXmlWin.refreshTree(selectedItems)
        else:
            self.saveXmlWin.refreshTree(self.currentBlurNode)

    def callOpenXml(self):
        self.toRestore = []
        for el in self.__dict__.values():
            try:
                if self.isEnabled():
                    el.setEnabled(False)
                    self.toRestore.append(el)
            except Exception:
                continue

        self.saveXmlWin = utils.launchDialog(
            self,
            storeXml.StoreXml,
            self.saveXmlWin,
            modal=False,
            instanced=True,
        )

        self.saveXmlWin.setEnabled(True)
        self.saveXmlWin.setUpFilePicker(store=False)

    # ------------------- INIT ----------------------------------------------------
    def __init__(self, parent=None):
        super().__init__(parent)

        self.addTimeLine = True
        self.applyScriptJob = True

        self.currentBlurNode = ""
        self.currentGeom = ""
        self.currentGeometries = []
        self.currentGeometriesIndices = []
        self.currentPose = ""
        self.copiedFrame = ""

        self.addPoseWin = None
        self.blurDeformQueryMeshesWin = None
        self.saveXmlWin = None

        mel.eval("makePaintable -attrType multiFloat -sm deformer blurSculpt weights")

        self.offset = 0.001
        if cmds.optionVar(exists="blurScluptOffset"):
            self.offset = cmds.optionVar(query="blurScluptOffset")

        # load the ui
        QtCompat.loadUi(utils.getUiFile(__file__), self)
        self._setButtonIcons()

        self.progressBar.hide()
        self.blueCol = QtGui.QColor(50, 50, 100)

        self.uiDisconnectMatrixBTN.setIcon(utils.ICONS["disconnect"])
        self.uiDisconnectMatrixBTN.setText("")

        self.uiRefreshBTN.setIcon(utils.ICONS["refresh"])
        self.uiRefreshBTN.setText("")
        self.uiFromSelectionBTN.setIcon(utils.ICONS["fromScene"])
        self.uiFromSelectionBTN.setText("")
        self.uiEmptyFrameBTN.setIcon(utils.ICONS["empty"])
        self.uiEmptyFrameBTN.setText("")

        self.uiEditModeBTN.setIcon(utils.ICONS["edit"])
        self.uiExitEditModeBTN.setIcon(utils.ICONS["cancelEdit"])

        self.uiOptionsBTN.setIcon(utils.ICONS["gear"])
        self.uiOptionsBTN.setText("")

        self.uiFramesTW.setSelectionMode(
            QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection
        )

        self.popup_menu = QtWidgets.QMenu()
        self.popup_option = QtWidgets.QMenu()

        self._doff_Action: QtGui.QAction | None = None
        self._single_select_actions: list[QtGui.QAction | None] = []
        self._paste_actions: list[QtGui.QAction | None] = []

        self.create_popup_menu()

        self.uiFramesTW.contextMenuEvent = self.on_context_menu

        self.uiPoseGB.toggled.connect(self.resizePoseInfo)
        self.uiRefreshBTN.clicked.connect(self.refresh)
        self.uiFromSelectionBTN.clicked.connect(self.selectFromScene)
        self.uiEmptyFrameBTN.clicked.connect(self.addEmptyFrame)

        # - delete
        self.uiDeleteBlurNodeBTN.clicked.connect(self.delete_sculpt)
        self.uiRmvMeshToBlurNodeBTN.clicked.connect(self.rmvMeshFromDeformer)
        self.uiDeleteFrameBTN.clicked.connect(self.delete_frame)
        self.uiDeletePoseBTN.clicked.connect(self.delete_pose)
        # - Add
        self.uiAddBlurNodeBTN.clicked.connect(self.addDeformer)
        self.uiAddMeshToBlurNodeBTN.clicked.connect(self.addMeshToDeformer)
        self.uiAddFrameBTN.clicked.connect(self.addNewFrame)
        self.uiAddPoseBTN.clicked.connect(self.callAddPose)
        self.uiEditModeBTN.clicked.connect(self.enterEditMode)
        self.uiExitEditModeBTN.clicked.connect(self.exitEditMode)

        self.uiPickTransformBTN.clicked.connect(self.connectMatrix)
        self.uiDisconnectMatrixBTN.clicked.connect(self.disConnectMatrix)

        self.uiBlurNodesTW.itemDoubleClicked.connect(self.doubleClickChannel)

        # time slider part
        if self.addTimeLine:
            self.blurTimeSlider = extraWidgets.TheTimeSlider(self)
            self.layout().addWidget(self.blurTimeSlider)
        self.uiPoseGB.setChecked(False)

        self.uiPosesTW.currentItemChanged.connect(self.refreshPoseInfo)
        self.uiPosesTW.itemChanged.connect(self.renamePose)

        self.treeHasMultiSelection = False
        self.uiBlurNodesTW.mousePressEvent = self.uiBlurNodesTWMPE
        self.uiBlurNodesTW.itemClicked.connect(self.changedSelection)

        self.uiFramesTW.itemChanged.connect(self.changeTheFrame)
        self.uiFramesTW.itemSelectionChanged.connect(self.selectFrameInTimeLine)

        self.uiFramesTW.mousePressEvent = self.uiFramesTWMPE

        self.uiEnvelopeWg = extraWidgets.SpinnerWidget("", singleStep=1.0, precision=1)
        self.uiEnvelopeWg.setParent(self.label)
        self.uiEnvelopeWg.move(50, 0)
        self.uiEnvelopeWg.resize(50, 25)

    def _setButtonIcons(self):
        """Set the icons for some buttons"""
        for nameBtn in ["PoseBTN", "FrameBTN", "BlurNodeBTN"]:
            for nm in ["Add", "Delete"]:
                btn = self.__dict__[f"ui{nm}{nameBtn}"]
                btn.setIcon(utils.ICONS[nm])
                if (nameBtn, nm) == ("FrameBTN", "Add"):
                    btn.setIcon(utils.ICONS["addFrame"])
                btn.setText("")

        for nameBtn in ["AddMeshToBlurNode", "RmvMeshToBlurNode"]:
            btn = self.__dict__[f"ui{nameBtn}BTN"]
            btn.setIcon(utils.ICONS[nameBtn])
            btn.setText("")

        for nm in ["BlurNodes", "Frames", "Poses"]:
            self.__dict__["ui" + nm + "TW"].setRootIsDecorated(False)

    def uiFramesTWMPE(self, event):
        if event.button() == QtCore.Qt.MouseButton.MiddleButton:
            pos = event.pos()
            self.clickedItem = self.uiFramesTW.itemAt(pos)
            self.jumpToFrame()
        QtWidgets.QTreeWidget.mousePressEvent(self.uiFramesTW, event)

    def uiBlurNodesTWMPE(self, *args):
        shiftPressed = args[0].modifiers() == QtCore.Qt.KeyboardModifier.ShiftModifier
        ctrlPressed = shiftPressed or (
            args[0].modifiers() == QtCore.Qt.KeyboardModifier.ControlModifier
        )

        if ctrlPressed:
            if shiftPressed:
                self.uiBlurNodesTW.setSelectionMode(
                    QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection
                )
            else:
                self.uiBlurNodesTW.setSelectionMode(
                    QtWidgets.QAbstractItemView.SelectionMode.MultiSelection
                )
            with extraWidgets.toggleBlockSignals(
                [self.uiBlurNodesTW, self.uiPosesTW, self.uiFramesTW]
            ):
                self.uiPosesTW.clear()
                self.uiFramesTW.clear()
        else:
            self.uiBlurNodesTW.setSelectionMode(
                QtWidgets.QAbstractItemView.SelectionMode.SingleSelection
            )
        self.treeHasMultiSelection = ctrlPressed
        QtWidgets.QTreeWidget.mousePressEvent(self.uiBlurNodesTW, *args)

    def selectProximityKey(self):
        if self.applyScriptJob:
            currTime = cmds.currentTime(query=True)
            self.selectFrameTime(currTime)
        else:
            self.applyScriptJob = True

    def addtheCallBack(self):
        self.playBackScript = cmds.scriptJob(
            event=["playbackRangeChanged", self.blurTimeSlider.updateKeys],
            protected=True,
        )
        self.timeSliderChange = cmds.scriptJob(
            event=["timeChanged", self.selectProximityKey], protected=True
        )

    def deleteScriptJob(self):
        cmds.scriptJob(kill=self.playBackScript, force=True)
        cmds.scriptJob(kill=self.timeSliderChange, force=True)

    def refreshForShow(self):
        if not cmds.pluginInfo("blurdeform", query=True, loaded=True):
            cmds.loadPlugin("blurdeform")

        if self.addTimeLine:
            self.addtheCallBack()
            self.blurTimeSlider.deleteKeys()

        self.currentBlurNode = ""
        self.currentGeom = ""
        self.currentPose = ""
        self.resForDuplicate = []

        cmds.evalDeferred(self.refresh)

    def showEvent(self, event):
        self.refreshForShow()
        super().showEvent(event)

    def closeEvent(self, event):
        if self.addTimeLine:
            self.deleteScriptJob()
        super().closeEvent(event)
