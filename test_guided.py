import copy
import unittest
import guided
import server

class GuidedTests(unittest.TestCase):
    def setUp(self):
        self.settings={'prices':{s:1500 for s in server.SIZES},'extra_prices':{s:300 for s in server.EXTRAS},'free_limits':{s:2 for s in server.SIZES}}
        self.s=guided.start('11999999999',500)
    def take(self, value):
        self.s,result=guided.step(self.s,value,self.settings,server.SIZES,server.COMPLEMENTS,server.EXTRAS,server.validate_order)
        return result
    def to_payment(self):
        for v in ['Cliente fictício','Rua teste, 10','500 ml','Banana','Granola',guided.NEXT,'Nutella',guided.NEXT,guided.NO]: self.take(v)
    def test_complete_and_confirm(self):
        self.to_payment(); result=self.take('PIX')
        self.assertEqual(result['stage'],'confirm');self.assertEqual(result['quote']['total'],2300)
        result=self.take(guided.CONFIRM)
        self.assertEqual(result['stage'],'confirmed');self.assertEqual(result['raw_order']['items'][0]['complements'],['Banana','Granola'])
        self.assertEqual(result['raw_order']['items'][0]['extras'],['Nutella'])
        with self.assertRaises(ValueError): self.take(guided.CONFIRM)
    def test_price_change_requires_new_confirmation(self):
        self.to_payment();self.take('PIX');self.settings['prices']['500 ml']=2000
        result=self.take(guided.CONFIRM);self.assertEqual(result['stage'],'confirm');self.assertEqual(result['quote']['total'],2800)
        self.assertEqual(self.take(guided.CONFIRM)['stage'],'confirmed')
    def test_limit_and_cancel(self):
        for v in ['Cliente','Endereço','300 ml','Banana','Granola']: self.take(v)
        before=copy.deepcopy(self.s)
        with self.assertRaises(ValueError): self.take('Morango')
        self.assertEqual(before,self.s)
        self.assertEqual(self.take(guided.CANCEL)['stage'],'cancelled')
        with self.assertRaises(ValueError): self.take('Banana')
    def test_missing_delivery_fee(self):
        with self.assertRaises(ValueError): guided.start('11999999999',None)
    def test_multiple_products(self):
        for v in ['Cliente','Rua 1','300 ml',guided.NEXT,guided.NEXT,guided.YES,'700 ml',guided.NEXT,guided.NEXT,guided.NO,'Dinheiro']: self.take(v)
        self.assertEqual(self.take(guided.CONFIRM)['quote']['total'],3500)

if __name__=='__main__': unittest.main(verbosity=2)
