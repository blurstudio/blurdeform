import difflib
from typing import TYPE_CHECKING

from maya import cmds
from Qt import QtCompat, QtCore, QtWidgets

from .utils import getUiFile

try:
    # Blur adds some extra signal handling to the top-level dialogs
    from blurdev.gui import Dialog
except ImportError:
    Dialog = QtWidgets.QDialog

if TYPE_CHECKING:
    Dialog = QtWidgets.QDialog


class BlurDeformQueryMeshes(Dialog):
    if TYPE_CHECKING:
        buttonBox: QtWidgets.QDialogButtonBox
        uiMeshesLW: QtWidgets.QTreeWidget
        uiQuestionLbl: QtWidgets.QLabel

    def __init__(
        self, parent=None, lstMeshes=None, listToSelect=None, addComboMeshes=None
    ):
        super().__init__(parent)
        self.btnClicked = None
        self.listSelectedMeshes = []

        # load the ui
        self.parentWindow = parent
        QtCompat.loadUi(getUiFile(__file__), self)

        self.buttonBox.clicked.connect(self.infoClick)
        self.buttonBox.button(QtWidgets.QDialogButtonBox.StandardButton.Yes).setText(
            "Add Selected"
        )
        self.buttonBox.button(
            QtWidgets.QDialogButtonBox.StandardButton.YesToAll
        ).setText("Add All")

        self.setWindowTitle("Pick meshes to Add")

        self.addComboMeshes = None
        self.refreshWindow(lstMeshes, listToSelect, addComboMeshes)

    def closeEvent(self, event):
        self.listSelectedMeshes = []  # same as rejected
        super().closeEvent(event)

    def refreshWindow(self, lstMeshes, listToSelect, addComboMeshes):
        self.addComboMeshes = addComboMeshes

        nbVtxOrig = []
        if self.addComboMeshes:
            self.uiMeshesLW.setHeaderHidden(False)
            self.uiMeshesLW.setColumnCount(2)
            self.uiMeshesLW.setHeaderLabels(["selection", "deformedMeshes"])
            nbVtxOrig = [
                cmds.polyEvaluate(el, vertex=True) for el in self.addComboMeshes
            ]
            origName_nbOrigVtx = list(zip(self.addComboMeshes, nbVtxOrig))

        else:
            self.uiMeshesLW.setHeaderHidden(True)
            self.uiMeshesLW.setColumnCount(1)
            origName_nbOrigVtx = []

        self.listSelectedMeshes = []
        self.uiMeshesLW.clear()
        for ind, nm in enumerate(lstMeshes):
            print(nm)
            item = QtWidgets.QTreeWidgetItem(self.uiMeshesLW)
            item.setText(0, nm)
            item.setFlags(
                item.flags()
                | QtCore.Qt.ItemFlag.ItemIsEditable
                | QtCore.Qt.ItemFlag.ItemIsUserCheckable
            )
            if self.addComboMeshes:
                cb = QtWidgets.QComboBox(self)
                cb.addItems(self.addComboMeshes)
                self.uiMeshesLW.setItemWidget(item, 1, cb)

                nbVtx = cmds.polyEvaluate(nm, vertex=True)
                lstOrigNm = [
                    origName
                    for origName, nbOrigVtx in origName_nbOrigVtx
                    if nbVtx == nbOrigVtx
                ]
                ind = -1
                if len(lstOrigNm) > 1:
                    matchNames = difflib.get_close_matches(nm, lstOrigNm, 1, 0.2) or []
                    if matchNames:
                        ind = self.addComboMeshes.index(matchNames[0])
                    else:
                        print("matchName problem ", nm, lstOrigNm)

                elif len(lstOrigNm) == 1:
                    ind = nbVtxOrig.index(nbVtx)
                cb.setCurrentIndex(ind)
                if ind != -1:
                    item.setSelected(True)

            elif nm in listToSelect:
                item.setSelected(True)

    def infoClick(self, btn):
        self.btnClicked = btn

    def accept(self):
        addAll = self.btnClicked is self.buttonBox.button(
            QtWidgets.QDialogButtonBox.StandardButton.YesToAll
        )

        if addAll:
            looper = [
                self.uiMeshesLW.topLevelItem(i)
                for i in range(self.uiMeshesLW.topLevelItemCount())
            ]
        else:
            looper = self.uiMeshesLW.selectedItems()

        if self.addComboMeshes:
            self.listSelectedMeshes = []
            for item in looper:
                if item is None:
                    self.listSelectedMeshes.append(("", ""))
                else:
                    c1text = item.text(0)
                    curtext = self.uiMeshesLW.itemWidget(item, 1).currentText()
                    self.listSelectedMeshes.append((c1text, curtext))
        else:
            self.listSelectedMeshes = []
            for item in looper:
                c1text = item.text(0) if item is not None else ""
                self.listSelectedMeshes.append(c1text)

        super().accept()

    def reject(self):
        self.listSelectedMeshes = []
        super().accept()
