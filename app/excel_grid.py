"""Stream carrier grids while retaining the customer's cell/row formatting.

Only headers and helper sheets are loaded into openpyxl. Original carrier-row
styles are replayed from the template ZIP one row at a time; prices always come
from the application snapshot. This also prevents old destination rows from
remaining below the requested export range.
"""
from contextlib import contextmanager
from copy import deepcopy
import math,posixpath,re,tempfile,zipfile
import xml.etree.ElementTree as ET
from openpyxl.utils import get_column_letter,column_index_from_string

NS='http://schemas.openxmlformats.org/spreadsheetml/2006/main'
N='{'+NS+'}'
_INVALID=re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f]')


def sheet_files(archive):
    book=ET.fromstring(archive.read('xl/workbook.xml'))
    rels=ET.fromstring(archive.read('xl/_rels/workbook.xml.rels'))
    targets={r.get('Id'):(r.get('Target').lstrip('/') if r.get('Target').startswith('/') else posixpath.normpath('xl/'+r.get('Target'))) for r in rels}
    return {s.get('name'):targets[s.get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id')] for s in book.find(N+'sheets')}


class GridStream:
    def __init__(self,template,excluded):
        self.template=template;self.excluded=set(excluded)
        with zipfile.ZipFile(template) as z:self.sources={k:v for k,v in sheet_files(z).items() if k not in excluded}
        self.routes=[];self.values={};self.mapping={}

    @contextmanager
    def outline(self):
        # An on-disk outline avoids keeping a second compressed workbook in RAM.
        with tempfile.TemporaryFile('w+b') as out:
            with zipfile.ZipFile(self.template) as source,zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as target:
                carrier_files=set(self.sources.values())
                for entry in source.infolist():
                    raw=source.read(entry.filename)
                    if entry.filename in carrier_files:
                        root=ET.fromstring(raw);data=root.find(N+'sheetData')
                        for row in list(data):
                            if int(row.get('r','0'))>1:data.remove(row)
                        dim=root.find(N+'dimension')
                        if dim is not None:dim.set('ref','A1:BL1')
                        raw=ET.tostring(root,encoding='utf-8',xml_declaration=True)
                    target.writestr(entry,raw)
            out.seek(0);yield out

    def bind(self,routes,values,mapping,profiles):
        self.routes=routes;self.values=values;self.mapping=mapping;self.profiles=profiles

    def _row(self,pattern,index,title):
        row=deepcopy(pattern);row.set('r',str(index));row.attrib.pop('spans',None)
        styled={}
        for cell in row:
            if cell.tag!=N+'c':continue
            col=re.sub(r'\d','',cell.get('r',''))
            if not col:continue
            cell.set('r',col+str(index));cell.attrib.pop('t',None)
            for child in list(cell):cell.remove(child)
            styled[col]=cell
        route=self.routes[index-2];co=self.mapping.get(title)
        values=[index-1,*route]+[self.values.get((route,co,p['id'])) for p in self.profiles]
        for col,value in enumerate(values,1):
            letter=get_column_letter(col);cell=styled.get(letter)
            if cell is None:
                if value is None:continue
                cell=ET.Element(N+'c',{'r':letter+str(index)})
                styled[letter]=cell;row.append(cell)
            if value is None:continue
            if isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value):
                ET.SubElement(cell,N+'v').text=str(value)
            else:
                cell.set('t','inlineStr');text=ET.SubElement(ET.SubElement(cell,N+'is'),N+'t')
                text.set('{http://www.w3.org/XML/1998/namespace}space','preserve')
                text.text=_INVALID.sub('',str(value))[:32767]
        row[:]=sorted(list(row),key=lambda c:column_index_from_string(re.sub(r'\d','',c.get('r','A'))))
        return ET.tostring(row,encoding='utf-8')

    def write_sheet(self,title,outline,target):
        root=ET.fromstring(outline);data=root.find(N+'sheetData')
        # Comments can have added sparse body cells. Their relationships remain,
        # but their values must be written from the same streamed snapshot.
        for row in list(data):
            if int(row.get('r','0'))>1:data.remove(row)
        n=len(self.routes)+1;dim=root.find(N+'dimension')
        if dim is not None:dim.set('ref',f'A1:BL{n}')
        marker='TARIFF_GRID_STREAM_ROWS';data[-1].tail=marker
        prefix,suffix=ET.tostring(root,encoding='utf-8',xml_declaration=True).split(marker.encode(),1)
        target.write(prefix)
        source=self.sources.get(title) or self.sources['ДЛ'] # same customer form for Baikal
        fallback=None;next_index=2
        with zipfile.ZipFile(self.template) as z,z.open(source) as stream:
            for _,row in ET.iterparse(stream,events=('end',)):
                if row.tag!=N+'row':continue
                index=int(row.get('r','0'))
                if index<2:row.clear();continue
                if fallback is None:fallback=deepcopy(row)
                while next_index<index and next_index<=n:
                    target.write(self._row(fallback,next_index,title));next_index+=1
                if next_index<=n:
                    target.write(self._row(row,next_index,title));next_index+=1
                row.clear()
                if next_index>n:break
        fallback=fallback if fallback is not None else ET.Element(N+'row')
        while next_index<=n:
            target.write(self._row(fallback,next_index,title));next_index+=1
        target.write(suffix)
