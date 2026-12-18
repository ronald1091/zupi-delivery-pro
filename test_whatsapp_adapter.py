import hashlib
import hmac
import json
import os
import unittest
import guided
import server
import whatsapp_adapter as wa

class WhatsAppAdapterTests(unittest.TestCase):
    def setUp(self):
        self.signing_material=os.urandom(32)
        self.payload={'object':'whatsapp_business_account','entry':[{'id':'conta-ficticia','changes':[{'field':'messages','value':{'metadata':{'phone_number_id':'numero-ficticio'},'messages':[{'id':'evento-ficticio','from':'5511999999999','timestamp':'1700000000','type':'text','text':{'body':'Olá'}}]}}]}]}
    def signed(self,payload=None):
        raw=json.dumps(payload or self.payload,ensure_ascii=False).encode()
        signature='sha256='+hmac.new(self.signing_material,raw,hashlib.sha256).hexdigest()
        return raw,signature
    def test_authentic_text_and_tampered_rejected(self):
        raw,sig=self.signed();events=wa.parse_signed_webhook(raw,sig,self.signing_material)
        self.assertEqual(events[0]['answer'],'Olá');self.assertEqual(events[0]['event_id'],'evento-ficticio')
        self.assertEqual(events[0]['sender_kind'],'phone')
        with self.assertRaises(ValueError):wa.parse_signed_webhook(raw+b' ',sig,self.signing_material)
        with self.assertRaises(ValueError):wa.parse_signed_webhook(raw,'sha256='+('0'*64),self.signing_material)
    def test_interactive_bsuid_and_status_ignored(self):
        msg=self.payload['entry'][0]['changes'][0]['value']['messages'][0]
        del msg['from'];del msg['text'];msg.update({'from_user_id':'US.12345','type':'interactive','interactive':{'type':'list_reply','list_reply':{'id':'__next__'}}})
        raw,sig=self.signed();event=wa.parse_signed_webhook(raw,sig,self.signing_material)[0]
        self.assertEqual((event['sender_kind'],event['sender_id'],event['answer']),('bsuid','US.12345','__next__'))
        del self.payload['entry'][0]['changes'][0]['value']['messages']
        raw,sig=self.signed();self.assertEqual(wa.parse_signed_webhook(raw,sig,self.signing_material),[])
    def test_unsupported_message_remains_explicit(self):
        self.payload['entry'][0]['changes'][0]['value']['messages'][0]['type']='image'
        raw,sig=self.signed();event=wa.parse_signed_webhook(raw,sig,self.signing_material)[0]
        self.assertEqual(event['kind'],'unsupported');self.assertNotIn('answer',event)
    def test_payload_list_and_recipient(self):
        result={'message':'Escolha os complementos.','choices':['Banana','__next__'],'selected':['Banana'],'limit':3}
        msg=wa.build_service_message({'kind':'phone','id':'5511999999999'},result)
        self.assertEqual(msg['to'],'+5511999999999');self.assertEqual(msg['type'],'interactive')
        self.assertEqual(msg['interactive']['action']['sections'][0]['rows'][1],{'id':'__next__','title':'Avançar'})
        self.assertIn('Banana',msg['interactive']['body']['text'])
        msg=wa.build_service_message({'kind':'bsuid','id':'US.123'}, {'message':'Informe seu nome.'})
        self.assertEqual(msg['recipient'],'US.123');self.assertNotIn('to',msg)
    def test_confirm_only_after_recording_and_summary(self):
        recipient={'kind':'phone','id':'5511999999999'}
        with self.assertRaises(ValueError):wa.build_service_message(recipient,{'stage':'confirmed','message':'Confirmado'})
        m=wa.build_service_message(recipient,{'stage':'confirmed','message':'Pedido registrado.','order_id':1})
        self.assertEqual(m['type'],'text')
        settings={'prices':{s:1500 for s in server.SIZES},'extra_prices':{s:300 for s in server.EXTRAS},'free_limits':{s:3 for s in server.SIZES}}
        session=guided.start('11999999999',500)
        for x in ['Cliente','Rua fictícia','500 ml','Banana',guided.NEXT,'Nutella',guided.NEXT,guided.NO,'PIX']:
            session,result=guided.step(session,x,settings,server.SIZES,server.COMPLEMENTS,server.EXTRAS,server.validate_order)
        body=wa.build_service_message(recipient,result)['interactive']['body']['text']
        for value in ['R$ 23,00','Rua fictícia','Banana','Nutella','PIX']:self.assertIn(value,body)
    def test_rejects_invalid_options_and_phone(self):
        with self.assertRaises(ValueError):wa.build_service_message({'kind':'phone','id':'123'},{'message':'Oi'})
        with self.assertRaises(ValueError):wa.build_service_message({'kind':'phone','id':'5511999999999'},{'message':'Escolha','choices':[str(x) for x in range(11)]})
        with self.assertRaises(ValueError):wa.build_service_message({'kind':'phone','id':'5511999999999'},{'message':'Escolha','choices':['a'*25]})

if __name__=='__main__': unittest.main(verbosity=2)
