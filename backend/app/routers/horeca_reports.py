from typing import Annotated
from app.services.report_folders import FolderPairs, folder_selection
import asyncio
from io import BytesIO
from datetime import datetime,timezone
from fastapi import APIRouter,Depends,HTTPException
from xlwt import Workbook
from pydantic import BaseModel,Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.database import get_db
from app.models import HorecaReport,Scenario,SmtpConfig
from app.services.email_recipients import parse_recipient_emails
from app.services.horeca_links import horeca_link_expires_at
from app.services.horeca_report_utils import limit_horeca_products,omir_codes
from app.services.scenarios import _send
from app.services.vrcatalog import VrCatalogError,get_catalog_images

router=APIRouter(prefix="/reports/horeca",tags=["Отчеты HoReCa"])
class SendSelection(BaseModel):keys:list[str]=Field(min_length=1,max_length=10000)

async def _report(token:str,db):
 report=await db.scalar(select(HorecaReport).where(HorecaReport.token==token))
 if not report:raise HTTPException(404,"Отчет не найден или ссылка недействительна")
 try:expires_at=horeca_link_expires_at(report.token,report.created_at)
 except ValueError:raise HTTPException(404,"Отчет не найден или ссылка недействительна") from None
 if expires_at is not None and datetime.now(timezone.utc)>=expires_at:
  raise HTTPException(410,"Срок действия ссылки истёк. Ссылка действительна 10 суток (240 часов) с момента создания.")
 return report

@router.get("/{token}")
async def get_report(token:str,db:AsyncSession=Depends(get_db),folders:Annotated[FolderPairs,Depends(folder_selection)]=None):
 report=await _report(token,db)
 products=limit_horeca_products(report.products)
 if folders is not None:
  from app.services.product_analytics import product_key
  keys={product_key(article,code) for code,article in folders}
  products=[item for item in products if item.get("key") in keys or product_key(item.get("article"),item.get("code")) in keys]
 return {"period_start":report.period_start,"period_end":report.period_end,"products":products}

@router.get("/{token}/images")
async def get_report_images(token:str,db:AsyncSession=Depends(get_db)):
 report=await _report(token,db);products=[dict(item) for item in limit_horeca_products(report.products)];missing={item.get("key") for item in products if item.get("key") and not item.get("photo")}
 if missing:
  try:
   images=await get_catalog_images(missing)
   for item in products:
    if not item.get("photo"):item["photo"]=images.get(item.get("key"))
   report.products=products;await db.commit()
  except VrCatalogError:return {"images":{}}
 return {"images":{item["key"]:item["photo"] for item in products if item.get("key") and item.get("photo")}}

@router.post("/{token}/send")
async def send_report(token:str,data:SendSelection,db:AsyncSession=Depends(get_db)):
 report=await _report(token,db);scenario=await db.get(Scenario,report.scenario_id);smtp=await db.get(SmtpConfig,1)
 if not scenario or not smtp:raise HTTPException(409,"Настройки сценария или SMTP не найдены")
 selected=set(data.keys);products=[item for item in report.products if item.get("key") in selected]
 if not products:raise HTTPException(422,"Не выбраны товары для отправки")
 try:recipients=parse_recipient_emails(scenario.reply_emails)
 except ValueError as exc:raise HTTPException(422,str(exc)) from exc
 book=Workbook();sheet=book.add_sheet("Товары")
 # Первая строка намеренно остается пустой согласно формату импорта ОМиР.
 for index,code in enumerate(omir_codes(products),1):sheet.write(index,0,code)
 sheet.panes_frozen=True;sheet.horz_split_pos=1;sheet.col(0).width=24*256
 output=BytesIO();book.save(output)
 try:await asyncio.to_thread(_send,smtp,recipients,"Товары HoReCa для ОМиР",f"Выбрано товаров: {len(products)}",output.getvalue())
 except Exception as exc:raise HTTPException(502,f"Не удалось отправить письмо: {exc}") from exc
 return {"sent":True,"products":len(products),"recipients":len(recipients)}
