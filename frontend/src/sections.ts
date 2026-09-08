/**
 * The four places this application has.
 *
 * Declared once, in order, and used by both the sidebar and the router. A
 * section added here appears in the navigation and gets a URL without anything
 * else being touched.
 */
import type { ComponentType } from 'react';

import { BriefcaseIcon, CoinIcon, DocumentIcon, PersonIcon, SparkIcon } from './components/icons';

export type Section = 'sobre-mim' | 'habilidades' | 'vagas' | 'gerar' | 'planos';

export interface SectionDefinition {
  id: Section;
  label: string;
  title: string;
  blurb: string;
  Icon: ComponentType;
}

export const SECTIONS: SectionDefinition[] = [
  {
    id: 'sobre-mim',
    label: 'Sobre mim',
    title: 'Sobre mim',
    blurb: 'O que existe no perfil. Nada fora disto pode entrar num currículo.',
    Icon: PersonIcon,
  },
  {
    id: 'habilidades',
    label: 'Minhas habilidades',
    title: 'Minhas habilidades',
    blurb: 'O repertório inteiro, por família. O modelo escolhe daqui e não acrescenta.',
    Icon: SparkIcon,
  },
  {
    id: 'vagas',
    label: 'Vagas',
    title: 'Vagas',
    blurb: 'As vagas para as quais um currículo já foi montado.',
    Icon: BriefcaseIcon,
  },
  {
    id: 'gerar',
    label: 'Gerar currículo',
    title: 'Gerar currículo',
    blurb: 'Cole o anúncio de um lado, leia o PDF do outro.',
    Icon: DocumentIcon,
  },
  {
    id: 'planos',
    label: 'Planos e créditos',
    title: 'Planos e créditos',
    blurb: 'Um crédito por currículo. O que falhar não é cobrado.',
    Icon: CoinIcon,
  },
];

export const DEFAULT_SECTION: Section = 'sobre-mim';

export function sectionFromHash(hash: string): Section {
  const found = SECTIONS.find((section) => section.id === hash.replace(/^#\/?/, ''));

  return found ? found.id : DEFAULT_SECTION;
}
