"""Testes unitários do adaptador: não acessam PostgreSQL nem usam credenciais."""
import importlib.util
import unittest
from unittest.mock import MagicMock, patch
import server


@unittest.skipUnless(importlib.util.find_spec('psycopg'), 'psycopg não instalado')
class PostgresAdapterTests(unittest.TestCase):
    def test_placeholder_commit_and_close(self):
        db=MagicMock()
        with patch('psycopg.connect',return_value=db):
            with server.PgConnection('postgresql://example.invalid/test') as conn:
                conn.execute('SELECT * FROM orders WHERE id=? AND status=?',(1,'RECEBIDOS'))
        db.execute.assert_called_once_with('SELECT * FROM orders WHERE id=%s AND status=%s',(1,'RECEBIDOS'))
        db.commit.assert_called_once_with()
        db.rollback.assert_not_called()
        db.close.assert_called_once_with()

    def test_executescript_ignores_comments_with_semicolons(self):
        db=MagicMock()
        with patch('psycopg.connect',return_value=db):
            with server.PgConnection('postgresql://example.invalid/test') as conn:
                conn.executescript('CREATE TABLE a (id INT);\n  -- comentário; não é comando?\nCREATE TABLE b (id INT);')
        sent=[call.args[0].strip() for call in db.execute.call_args_list]
        self.assertEqual(sent,['CREATE TABLE a (id INT)','CREATE TABLE b (id INT)'])

    def test_exception_rolls_back_and_closes(self):
        db=MagicMock()
        with patch('psycopg.connect',return_value=db):
            with self.assertRaises(ValueError):
                with server.PgConnection('postgresql://example.invalid/test'):
                    raise ValueError('erro fictício')
        db.rollback.assert_called_once_with()
        db.commit.assert_not_called()
        db.close.assert_called_once_with()

    def test_failed_commit_still_closes(self):
        import psycopg
        db=MagicMock()
        db.commit.side_effect=psycopg.OperationalError('erro fictício')
        with patch('psycopg.connect',return_value=db):
            with self.assertRaises(psycopg.OperationalError):
                with server.PgConnection('postgresql://example.invalid/test'):
                    pass
        db.close.assert_called_once_with()

if __name__ == '__main__':
    unittest.main()
